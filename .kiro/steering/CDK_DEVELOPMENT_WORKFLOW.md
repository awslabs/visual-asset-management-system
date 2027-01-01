---
inclusion: fileMatch
fileMatchPattern: ["infra/**"]
---

# VAMS CDK Development Workflow & Rules

This document provides comprehensive guidelines for developing and extending the VAMS CDK infrastructure. Follow these rules to ensure consistency, quality, and maintainability across all CDK implementations.

> **Steering Document Sync (bidirectional):** This document mirrors the Claude Code steering in `infra/CLAUDE.md` (and cross-cutting rules in the root `CLAUDE.md`). Its pipeline development sections are also the Kiro counterpart for `infra/lib/nestedStacks/pipelines/CLAUDE.md` and `backendPipelines/CLAUDE.md`. Whenever you change a rule, pattern, or convention here, make the equivalent change in the matching `CLAUDE.md` file(s) in the same change — and whenever those `CLAUDE.md` files change, reflect it back here. Keep the two sets of documents saying the same thing.

> **Add-on steering:** an add-on's own steering lives in `.kiro/steering/ADDON_*.md` (`inclusion: fileMatch`), which loads when you edit that add-on's files; this document covers core and the lanes an add-on plugs into.

## 🏗️ **Architecture Overview**

### **CDK Project Structure Standards**

```
infra/
├── bin/
│   └── infra.ts              # CDK entry point with stack orchestration
├── config/
│   ├── config.ts             # Main configuration system with interfaces
│   ├── configFile.ts         # resolveConfigFilePath(): CDK context `configFile` names the file (default config.json;
│   │                         #   a name or relative path resolves relative to config/, an absolute path is used as given;
│   │                         #   config.<name>.json files other than config.template.*.json are gitignored)
│   ├── outboundEndpoint.ts   # Endpoint host checks: isInternalHostname for outbound endpoints VAMS sends
│   │                         #   credentials to (Physna, Miris), isLocalHostname for in-VPC endpoints (EDH);
│   │                         #   ConfigBuilder mirror: ruleHelpers.ts
│   ├── config.json           # Deployment-specific configuration; the tracked copy equals
│   │                         #   config.template.commercial.json (test/config/configJsonTemplateParity.test.ts)
│   ├── saml-config.ts        # SAML authentication configuration
│   ├── addon/                # Add-on config lane: addonConfig.ts (ConfigAddonLane) + one <addon>Config.ts module per add-on
│   └── policy/               # IAM policy templates and configurations
├── common/
│   ├── vamsAppFeatures.ts    # Feature switch constants and enums (core)
│   ├── addonAppFeatures.ts   # Add-on feature switches (ADDON_APP_FEATURES)
│   ├── addonResourceParamKeys.ts   # Add-on SSM resource-name keys (mirrored in backend/backend/common/addonResourceNames.py)
│   ├── customAppFeatures.ts  # FORK EXTENSION POINT: custom feature switches (shipped empty)
│   └── customResourceParamKeys.ts  # FORK EXTENSION POINT: custom SSM resource-name keys (shipped empty)
├── lib/
│   ├── core-stack.ts         # Main orchestration stack
│   ├── cf-waf-stack.ts       # Web Application Firewall stack; buildWafStacks(app, config, apiOriginVerifyStack), called by bin/infra.ts
│   ├── apiOriginVerify-stack.ts  # CloudFront deployments: API origin verification secret (deploys before the WAF and core stacks)
│   ├── crossRegionBucketNotifications-stack.ts  # Per-Region S3 notification topics (+ regional CMK) for asset buckets outside the deployment Region
│   ├── nestedStacks/         # Modular nested stack implementations
│   │   ├── auth/             # Authentication (Cognito/External OAuth)
│   │   ├── apiLambda/        # API Gateway, Lambda layers, handlers
│   │   ├── storage/          # S3, DynamoDB, KMS encryption
│   │   ├── staticWebApp/     # CloudFront/ALB web deployment
│   │   ├── searchAndIndexing/ # OpenSearch (serverless/provisioned)
│   │   ├── pipelines/        # Use-case specific processing pipelines
│   │   ├── vpc/              # VPC, subnets, endpoints
│   │   ├── locationService/  # AWS Location Services integration
│   │   ├── addon/            # AddonBuilder, the add-on lane files (addonCsp, addonDefaultRoutes, addonDefaultConstraints,
│   │   │                     #   addonVpcEndpoints, addonWafExclusions, addonStackHelpers) and one directory per add-on:
│   │   │                     #   garnetFramework/, physna/, edhWorkstations/ (its own CLAUDE.md + ADDON_EDH_WORKSTATIONS.md), assetDataCatalog/ (its own CLAUDE.md + ADDON_ASSET_DATA_CATALOG.md)
│   │   ├── custom/           # FORK EXTENSION POINT: CustomBuilder + customResources.ts (shipped empty)
│   │   └── featureEnabled/   # Dynamic feature switch management
│   ├── constructs/           # Reusable CDK constructs
│   ├── helper/               # Service helpers and utility functions
│   │   ├── const.ts          # Partition-aware service endpoints
│   │   ├── s3AssetBuckets.ts # Global asset bucket registry
│   │   ├── security.ts       # KMS, CDK Nag, CSP, TLS enforcement, presigned URL bucket policy restrictions
│   │   └── webAppDeployment.ts # Web bundle upload (hashed assets / *.mjs / rest) with per-set Cache-Control
│   ├── aspects/              # CDK aspects for cross-cutting concerns
│   └── artefacts/            # Build artifacts and templates
├── test/                     # CDK unit and integration tests
└── gen/                      # Generated code and endpoints
```

### **Nested Stack Dependency Chain**

Each arrow is an explicit `addDependency()` call in `core-stack.ts`, so the chain reads bottom-up: a stack is created after everything it points to.

```
CoreVAMSStack (root)
  |
  +-- VPCBuilder (conditional: useGlobalVpc.enabled)
  +-- LambdaLayers
  +-- StorageResourcesBuilder (foundation: DynamoDB, S3, SNS, SQS, EventBridge, KMS, CloudWatch)
  |     |
  |     +-- ResourceNamesBuilder (publishes 81 SSM resource-name parameters)
  |     +-- AuthBuilder                                     -> storage, resourceNames
  |     +-- ApiBuilder (primary API route Lambda wiring)     -> storage, resourceNames
  |     +-- ApiBuilder2 (secondary API stack: Tags, Tag Types, Auth Constraints, asset history,
  |     |    the pipeline / pipeline template / workflow / workflow trigger / execution routes,
  |     |    and the compliance routes + trigger / workflow-callback Lambdas)
  |     |                                                    -> storage, resourceNames, ApiBuilder
  |     +-- ApiBuilder3 (the core jobsService and its /jobs routes in every deployment, plus audit log search and run-time bucket registration with its validation Lambda and canary role, each behind its switch; own template body budget) -> storage, resourceNames
  |     +-- SearchBuilder (OpenSearch, vector indexing, POST /search/nlp)  -> storage, resourceNames, ApiBuilder2,
  |     |                                                                    PipelineBuilder (when the system-workflow reindexer exists)
  |     |    (its system-workflow launcher invokes the ApiBuilder2 executeWorkflow Lambda by name; its vector
  |     |     reindexer launches the SYSTEM workflow the pipeline stack registers)
  |     +-- PipelineBuilder (all use-case pipelines)         -> storage, ApiBuilder2
  |     |    (its vamsSchema registration custom resources invoke an ApiBuilder2 Lambda)
  |     +-- AddonBuilder (one nested stack per enabled add-on) -> storage, resourceNames, ApiBuilder, ApiBuilder2
  |     |    (ApiBuilder only while an add-on that mints temporary session keys through
  |     |     apiKeyServiceFunction is on: usesApiKeyService; ApiBuilder2 only while an add-on invokes
  |     |     a function built there by name, such as the vamsSchema import, execute or execution
  |     |     functions: invokesVamsSchemaImportFunction)
  |     +-- CustomBuilder (fork extension point)             -> storage, resourceNames
  |     +-- RestApi (ApiNestedStack: API Gateway + authorizer)
  |     |                                                    -> storage, AuthBuilder, ApiBuilder,
  |     |                                                       ApiBuilder2, ApiBuilder3, SearchBuilder, AddonBuilder,
  |     |                                                       CustomBuilder
  |     +-- StaticWeb (CloudFront or ALB hosting)            -> storage, RestApi, AuthBuilder
  |
  +-- LocationService (conditional: useLocationService.enabled) -> StaticWeb (when the static
  |                                                                  web stack is built)
  +-- CustomFeatureEnabledConfig (writes enabled features to DynamoDB)
  +-- ResourceNameChunk<i> (root-stack SSM parameters, built last) -> storage, ApiBuilder2, SearchBuilder,
                                                                       StaticWeb, LocationService (each when a
                                                                       chunk value is read from it), AddonBuilder,
                                                                       CustomBuilder (when they publish names)
```

`RestApi` materializes the routes every API stack registered into `RouteRegistry`, which is why it depends on all of them rather than the reverse.

The resource-name chunk parameters (`resourceNameChunks.ts`) carry every core name again: the registry's, then the late core names stacks built after ResourceNamesBuilder publish with `publishLateCoreResourceName()` (`lateCoreResourceNames.ts`): the copy engine's function name (ApiBuilder2 records its existing parameter), the OpenSearch endpoint and index names (SearchBuilder, after the schema-deploy custom resource), the web URL (StaticWeb) and the map API key ARN (LocationService), each only when its feature is deployed. Then come the add-on and custom names. Every chunk waits for each stack a value is read from, so on the commercial default they are created or re-laid out at the end of the deploy; nothing depends on a chunk. Mirrors `infra/CLAUDE.md` "Resource-name chunk parameters".

### **Fork Extension Points (core + add-on + custom)**

An add-on is optional, upstream-maintained code enabled by configuration: it either integrates VAMS with an external solution deployed and run separately (Garnet Framework, Physna), supplying the VAMS-side components, or is a stand-alone non-core component that VAMS deploys in full when enabled (the licensed VNTANA and VEERUM viewers). Custom is fork code, which upstream ships empty. Upstream functionality goes in the add-on lane when it integrates an external solution, depends on an AWS service outside the tier-1 set, or implements a use-case lens for an industry; viewers and pipelines (with the pipeline system that runs them) keep their own lanes, and a fork uses the custom lane. The tier-1 AWS services are Amazon S3, DynamoDB, API Gateway, Lambda, IAM, Cognito, CloudFront, Application Load Balancer, Route 53, Amazon VPC and its endpoints, CloudFormation, AWS KMS, Step Functions, EventBridge, SQS, SNS, Secrets Manager, Systems Manager Parameter Store, CloudWatch, CloudTrail, AWS WAF and Certificate Manager. Search (Amazon OpenSearch Service) and the maps (Amazon Location Service) are core today and move to the add-on lane later, vector search (query-time Amazon Bedrock embedding, `app.vectorSearch.enabled`) is a recorded core exception behind its switch, and the AWS Deadline Cloud pipeline execution type (`app.pipelines.deadlineCloudExecutionTypeEnabled`) stays core as part of the optional pipeline system; no new feature that needs one of those services joins them in core. Every add-on has an on/off toggle in configuration and is off by default, except the Asset Data Catalog add-on, which is on by default in the commercial templates and off in the GovCloud and EU Sovereign templates. Definition, exemptions and current add-ons: `documentation/docusaurus-site/docs/developer/addons-overview.md`.

Every aggregated list is composed from a core part, an add-on part beside it (the add-on lanes in the table below; `ADDON_APP_FEATURES` is pushed by `AddonBuilderNestedStack.enabledFeatures`, which refuses a core value, and add-on resource-name keys are mirrored in `backend/backend/common/addonResourceNames.py` and published with `publishAddonResourceName()`) and a fork-owned custom part shipped empty. The WAF rule exclusions (`addonWafExclusions.ts`) are the exception and have no custom part: a fork changes its web ACLs in `config/policy/wafPolicyConfig.json`. Merge order is core, add-on, custom; `infra/test/addon/appFeatureLanes.test.ts` keeps the three feature enums disjoint. Core files name no add-on (`infra/test/addon/addonCoreSeparation.test.ts` scans each core aggregator beside its add-on lane file, the core files behind a generic add-on seam, and the few core files with no lane, which may hold only their allow-listed add-on lines, such as a Tailwind content glob). Permission object types for fork or add-on entities are backend constants, not CDK, and a fork type gets **no seeded constraint**: never extend `dynamodb-authdefaults-admin-construct.ts` or `dynamodb-authdefaults-ro-construct.ts` for one. The one exception is an add-on, which can seed default constraints for its own object types while it is enabled, through `lib/nestedStacks/addon/addonDefaultConstraints.ts`; the constructs append those after their core items, so the index-based ids of the core custom resources do not move. The core `auditLog` type is the one core type seeded for `admin` only (`initial_admin_allow_auditlog`, last of the core items); no other role is seeded for it. A fork adds CDK resources only in `lib/nestedStacks/custom/customResources.ts` (`buildCustomResources(scope, props)`), called inside the `CustomBuilder` stack with `config`, `storageResources`, `lambdaCommonBaseLayer`, `vpc`, `isolatedSubnets`, `privateSubnets` and the shared `registry`. Its Lambdas use the standard builder pattern and five security calls; its routes go through `attachFunctionToApi` and cannot be anonymous, nor make an earlier route anonymous (synth fails; `RouteRegistry` stores frozen descriptors); it publishes resource names with `publishCustomResourceName()` (a core key or an add-on key throws; both publish helpers share `nestedStacks/resourceNames/laneResourceNames.ts`), declared in `common/customResourceParamKeys.ts` and mirrored in `backend/backend/custom/customResourceNames.py`, and those parameters hold names only (a secret goes in a `secretsmanager.Secret` with the KMS key imported by ARN); it returns `CUSTOM_APP_FEATURES` values (`common/customAppFeatures.ts`; a `VAMS_APP_FEATURES` or `ADDON_APP_FEATURES` value fails synth); and it reads fork settings with `loadCustomConfig()` from `config/custom/customConfig.json`, which is outside `ConfigPublic`. `infra/test/api/apiRouteBackendCdkParity.test.ts` synthesizes with the committed `customConfig.json`, so every custom route must be registered under it. Walkthrough: `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

**Add-on lanes.** Each core splice below calls one add-on function and names no add-on; an add-on adds its entries in the lane file, and its own stack and steering live under `lib/nestedStacks/addon/<addon>/` (its `CLAUDE.md`) and in `.kiro/steering/ADDON_<ADDON>.md`.

| Lane                                        | Add-on file                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | Core side                                                                                                                                                                                                                                                                                                    |
| ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Feature switches                            | `common/addonAppFeatures.ts` (`ADDON_APP_FEATURES`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | `AddonBuilderNestedStack.enabledFeatures`, pushed by `core-stack.ts`, which also sets them, comma-separated, as `ADDON_FEATURES_ENABLED` on the route and constraint listing Lambdas (`addonFeatureListingFunctions`)                                                                                        |
| Asset capabilities                          | `common/addonAssetCapabilities.ts` (entries naming a `requiredFeature` with a feature resolver in the same file, or declaring `coreAvailability`, and an optional `isAvailable(config)` hook; backend twin `common/addonAssetCapabilities.py`), core file `common/assetCapabilities.ts`, availability `lib/helper/assetCapabilityAvailability.ts` (`VAMS_AVAILABLE_ASSET_CAPABILITIES` on the createAsset, asset service, config, createDatabase, database service and bucket sync Lambdas; each entry has 14 keys, the last, `allowedOnNewDatabases`, required with no default) |
| Resource-name keys                          | `common/addonResourceParamKeys.ts`, published with `publishAddonResourceName()` (`addonStackHelpers.ts`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | `common/resourceParamKeys.ts`, through `nestedStacks/resourceNames/laneResourceNames.ts` (mirror test: `test/storage/resourceNamesMirror.test.ts`)                                                                                                                                                           |
| System-pipeline ids                         | `common/addonSystemPipelines.ts` (re-exports `SYSTEM_WORKFLOW_DATABASE_ID`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | `common/systemPipelines.ts`, which holds the core ids and names no add-on                                                                                                                                                                                                                                    |
| Configuration                               | `config/addon/addonConfig.ts` (`ConfigAddonLane`) + one module per add-on                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | `config.ts`: the `ConfigAddonLane` join and four calls in `getConfig()`                                                                                                                                                                                                                                      |
| CSP origins                                 | `lib/nestedStacks/addon/addonCsp.ts` (`addonCspSources()`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | `lib/helper/security.ts`                                                                                                                                                                                                                                                                                     |
| Read-only role default routes               | `lib/nestedStacks/addon/addonDefaultRoutes.ts` (`addonReadOnlyApiRouteCriteria()`, `addonReadOnlyWebRouteCriteria()`)                                                                                                                                                                                                                                                                                                                                                                                                                                                            | `dynamodb-authdefaults-ro-construct.ts`                                                                                                                                                                                                                                                                      |
| Default constraints for add-on object types | `lib/nestedStacks/addon/addonDefaultConstraints.ts` (`addonAdminDefaultConstraints()`, `addonReadOnlyDefaultConstraints()`, `addonReadOnlyFixedIdConstraints()` for read-only items seeded under a fixed key)                                                                                                                                                                                                                                                                                                                                                                    | `dynamodb-authdefaults-admin-construct.ts`, `dynamodb-authdefaults-ro-construct.ts` (appended after the core items)                                                                                                                                                                                          |
| VPC interface endpoints and private subnets | `lib/nestedStacks/addon/addonVpcEndpoints.ts` (`addonInterfaceEndpoints()`, `addonNeedsPrivateSubnets()`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | `vpcBuilder-nestedStack.ts`: one loop after the core endpoint blocks, skipping an id a core block already created, and one term in the condition that adds the public and private subnet groups                                                                                                              |
| AWS WAF rule exclusions                     | `lib/nestedStacks/addon/addonWafExclusions.ts` (`addonWafRuleExclusions()`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | `buildWafStacks()` in `lib/cf-waf-stack.ts`, which applies them in both web ACLs                                                                                                                                                                                                                             |
| Artefacts bucket uploads                    | the add-on stack's own `BucketDeployment` under `addon/<addon>/` (`prune: false`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | `storageBuilder-nestedStack.ts`: the core artefacts upload prunes everything but `vamsSchema/*` and `addon/*` (`test/storage/artefactsBucketPrune.test.ts`)                                                                                                                                                  |
| Core-test hooks                             | `test/addon/support/addonTestHooks.ts` (`enableRouteContributingAddons()`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | `test/api/apiRouteBackendCdkParity.test.ts`                                                                                                                                                                                                                                                                  |
| Cross-stack inputs                          | `AddonBuilderNestedStackProps` (`apiKeyServiceFunction`, `registry`, the ApiBuilder2 function names `executeWorkflowV2FunctionName`, `importGlobalPipelineWorkflowV2FunctionName`, `executionAbortFunctionName` and `executionDetailsFunctionName`, `vpceSecurityGroup`, ...)                                                                                                                                                                                                                                                                                                    | `core-stack.ts`, with `addStackDependency()` on each producing stack (Rule 9); on ApiBuilder only while an enabled add-on invokes `apiKeyServiceFunction` (`usesApiKeyService`), and on ApiBuilder2 only while an enabled add-on invokes an ApiBuilder2 function by name (`invokesVamsSchemaImportFunction`) |

An add-on stack registers its routes with `attachFunctionToApi(this, fn, { routePath, method, registry: props.registry })`, the registry `AddonBuilder` passes it, only while its add-on is enabled.

An add-on route the seeded basic read-only role needs is a `route__path` criterion from `addonDefaultRoutes.ts`, never an edit of `dynamodb-authdefaults-ro-construct.ts`: `addonReadOnlyApiRouteCriteria()` joins its "Allow GET on API Paths" constraint and `addonReadOnlyApiPostRouteCriteria()` its "Allow POST on API Paths" constraint, for an add-on route that reads through a POST body. The core criteria's ids and order are unchanged (`test/addon/addonPostRoutes.test.ts`).

`publishAddonResourceName()` and `publishCustomResourceName()`: both helpers share `nestedStacks/resourceNames/laneResourceNames.ts`, which also records each name in the deployment's `ResourceNameRegistry` (found from the construct tree with `ResourceNameRegistry.of(scope)`; `core-stack.ts` attaches it), so the name reaches the chunk parameters with no change on the fork's side.

**Resource-name chunk parameters** (`nestedStacks/resourceNames/resourceNameChunks.ts`, `buildResourceNameChunks()` at the end of `core-stack.ts`): every registered name again (the core registry, then each add-on and custom stack's names in publication order), as JSON `{"v":1,"n":<n>,"i":<i>,"l":"<layout id>","m":{"<key>":"<name>",...}}` in standard-tier String parameters `<prefix>Chunks/<i>`, numbered 0..n-1 and packed per source: 7 core chunks in the shipped commercial, GovCloud and EU Sovereign configurations and an eighth for the EDH add-on's names with that add-on on (`test/storage/resourceNameChunks.test.ts` records the layout). Every chunk is a resource of the root core stack (construct id `ResourceNameChunk<i>`), reading nested values through nested-stack outputs: storage's are the ones ResourceNamesBuilder already reads, and each lane value adds one output to its stack (and one per stack between it and the root). Never move them into the owning nested stacks: a chunk's name is its index, the index of a later chunk shifts when an earlier source gains or loses a chunk, and CloudFormation creates the new owner's parameter before the old stack deletes its copy, so the update fails with `ParameterAlreadyExists`. In one stack a layout change only updates a chunk in place, adds the highest index or removes it (`buildResourceNameChunks()` refuses a nested scope; `resourceNameChunks.test.ts` and `custom/customResourceNameChunks.test.ts` assert the placement, that the root template keeps `BootstrapVersion` as its only parameter, and the template quotas). Every chunk carries the same explicit `DependsOn`: the nested stacks any chunk reads a value from (`nestedStacksReadBy()`; StorageResourcesBuilder, plus AddonBuilder or CustomBuilder when they publish names). A deploy that changes the layout therefore updates all chunks together after the last of those stacks, instead of a literal-valued or lane chunk updating at once while the core chunks wait for storage, which left readers on two layouts (and on the sweep) for as long as the storage update. No nested stack depends on a chunk, and the nested stacks' own order is unchanged (the tests check the root template for cycles). Chunks are sized at synth by the longest each value can be, from the AWS limits: a literal's own length, else the bound of its exact key (`TOKEN_MAX_LENGTH_BY_KEY`, for ARN-valued keys: `integration/orchestrationBusArn` 333, an EventBridge bus ARN with a 256-character name and allowances for any partition and Region), else the key's category limit (`TOKEN_MAX_LENGTH_BY_CATEGORY`: `dynamoTables` 255, `s3Buckets` 63, `cloudwatchLogGroups` 512), else 2,048 (`UNKNOWN_TOKEN_MAX_LENGTH`). A new registry key whose value is an ARN gets an entry in `TOKEN_MAX_LENGTH_BY_KEY` (`resourceNameChunks.test.ts` fails on a deploy-time value with neither bound), so the storage `register()` calls carry no size; every chunk's worst case stays within 4,096 characters and at most 100 chunks are allowed (the backend's `CHUNK_COUNT_LIMIT`). The layout id is a hash of n and the ordered keys of every chunk, so adding or moving a key changes every chunk's value, while a changed value (a replaced table) changes only its own chunk. The path is a sibling of the prefix, so the prefix sweep, `ssm_resource_lookup.py` and the `/resourceNames/` filters in the tests do not see the chunks; the per-key parameters stay published for them, for external bridge stacks and for rollback.

A new `ADDON_APP_FEATURES` value is mirrored in the backend (`backend/backend/common/addonFeatures.py`, held to the enum by `backend/tests/common/test_addon_features.py`), the CLI (`vamscli/addon_constants.py`, `tests/test_constants_contract.py`) and the web app (`web/src/addons/addonFeatures.ts`, `addonFeatures.test.ts`). `core-stack.ts` passes the enabled ones, comma-separated (empty with no add-on), as `ADDON_FEATURES_ENABLED` to the route and constraint listing Lambdas, so a disabled add-on's routes and object types are neither listed nor checked (`test/addon/addonFeatureListings.test.ts`).

### **Cross-Stack Shared Interfaces**

**`storageResources`** (defined in `storageBuilder-nestedStack.ts`):

```typescript
interface storageResources {
    encryption: { kmsKey?: kms.IKey };
    s3: {
        assetAuxiliaryBucket: s3.Bucket;
        artefactsBucket: s3.Bucket;
        accessLogsBucket: s3.Bucket;
    };
    // No sqs member: for each registered asset-bucket record the builder creates an object-created
    // and an object-deleted Amazon SQS queue, each with its own DLQ, consumed by that record's
    // bucket-sync Lambdas and wired locally, and each workflow trigger Lambda owns its own
    // queue + DLQ in lib/lambdaBuilder/workflowFunctions.ts.
    sns: {
        eventEmailSubscriptionTopic: sns.Topic;
        fileIndexerSnsTopic: sns.Topic;
        assetIndexerSnsTopic: sns.Topic;
        databaseIndexerSnsTopic: sns.Topic;
    };
    eventBridge: {
        orchestrationBus: events.EventBus; // Top-level VAMS orchestration event bus
        orchestrationBusAuditLogGroup: logs.LogGroup; // Starter audit rule target
        eventSourcePrefix: string; // Deployment-unique source prefix, e.g. "vams.prod-us-east-1"
    };
    cloudWatchAuditLogGroups: {
        authentication;
        authorization;
        fileUpload;
        fileDownload;
        fileDownloadStreamed;
        authOther;
        authChanges;
        actions;
        errors: logs.LogGroup;
    };
    dynamo: {
        // 61 DynamoDB tables -- see the interface at the top of storageBuilder-nestedStack.ts
        appFeatureEnabledStorageTable;
        assetLinksStorageTableV2;
        assetLinksMetadataStorageTable;
        assetStorageTable; // GSIs include AssetLocationGSI (PK locationBucket, SK locationKey, INCLUDE bucketId): the location index, read only after the assetLocationIndex migration marker exists (test/storage/assetLocationIndex.test.ts). An existing table accepts one new GSI per update, so add no second GSI to it in the same release
        assetUploadsStorageTable;
        assetVersionsStorageTable;
        assetFileVersionsStorageTable;
        assetFileVersionHistoryStorageTable; // GSIs: DatabaseIdAssetIdIndex (PK databaseId:assetId, SK versionId), WorkflowExecutionIdIndex (PK changeWorkflowExecutionId, SK databaseId:assetId:filePath; sparse — workflow-produced versions only)
        assetHistoryStorageTable;
        syncTrackingOutboundStorageTable;
        assetFileMetadataVersionsStorageTable;
        authEntitiesStorageTable;
        commentStorageTable; // V2: PK databaseId:assetId, SK commentId, LSI AssetVersionIdLSI (SK assetVersionId); the V1 table's name is published for migration tooling only
        constraintsStorageTable;
        databaseStorageTable;
        metadataSchemaStorageTableV2;
        databaseMetadataStorageTable;
        assetFileMetadataStorageTable;
        fileAttributeStorageTable;
        pipelineStorageTable; // V1; name published for migration tooling only
        rolesStorageTable;
        s3AssetBucketsStorageTable;
        subscriptionsStorageTable; // V2: PK eventName, SK entityName:databaseId:entityId; the V1 table's name is published for migration tooling only
        tagStorageTable;
        tagTypeStorageTable;
        tagStorageTableLegacy; // legacy tag table; name published for migration tooling only
        tagTypeStorageTableLegacy; // legacy tag type table; name published for migration tooling only
        userRolesStorageTable;
        userStorageTable;
        workflowExecutionsStorageTable; // V1; name published for migration tooling only
        workflowExecutionsStorageTableV2; // V2: PK workflowExecutionId, SK workflowDatabaseId:workflowId; GSI WorkflowExecutionsByWorkflowGSI
        pipelineExecutionsStorageTable; // PK pipelineExecutionId, SK workflowExecutionId; GSIs PipelineExecByWorkflowExecGSI / PipelineExecChainGSI / PipelineExecEndStateGSI
        pipelineExecutionInputFilesStorageTable; // PK pipelineExecutionId; GSI InputFilesByAssetGSI
        pipelineExecutionInputMetadataStorageTable;
        pipelineExecutionInputConfigurationStorageTable;
        pipelineExecutionOutputFilesStorageTable;
        pipelineExecutionOutputMetadataStorageTable;
        pipelineExecutionOutputResultsStorageTable;
        pipelineExecutionLogsStorageTable;
        workflowExecutionInputsStorageTable; // PK workflowExecutionId; GSI WorkflowExecInputsByAssetGSI (asset-scoped execution listing)
        workflowExecutionConfigurationStorageTable;
        apiKeyStorageTable: dynamodb.Table; // GSIs: apiKeyHashIndex (PK: apiKeyHash), userIdIndex (PK: userId)
        workflowStorageTable: dynamodb.Table; // V1; name published for migration tooling only
        // assetVersionsStorageTable has GSI: databaseIdAssetIdIndex (PK: databaseId:assetId, SK: assetVersionId)

        // Pipeline + workflow V2 data model tables
        pipelineStorageTableV2: dynamodb.Table; // PK databaseId, SK pipelineId; GSIs PipelinesByDatabaseGSI / PipelinesByCategoryGSI / PipelinesByDateGSI
        pipelineTemplatesStorageTable: dynamodb.Table; // PK pipelineDatabaseId:pipelineId, SK templateId
        pipelineTemplateTagSchemaStorageTable: dynamodb.Table; // PK tagSchemaId, SK pipelineDatabaseId:pipelineId:templateId; GSI TagSchemaByTemplateGSI
        workflowStorageTableV2: dynamodb.Table; // PK databaseId, SK workflowId; GSIs WorkflowsByDatabaseGSI / WorkflowsByCategoryGSI / WorkflowsByDateGSI
        workflowTriggersStorageTable: dynamodb.Table; // PK workflowDatabaseId:workflowId, SK triggerType; GSI TriggersByBaseTypeGSI (PK triggerBaseType — the BARE type)
        // Vector search + workflow coordination tables
        vectorEmbeddingsStorageTable: dynamodb.Table; // PK databaseId:assetId, SK fileVersionKey (+ "#" + segment key on a segment item); vector index vec-<model slug>-<dims> on `embedding` with seven INLINE_FILTER attributes (fixed at index creation), only when app.vectorSearch.enabled
        workflowExecutionLocksStorageTable: dynamodb.Table; // PK lockKey; TTL expiresAt; GSI WorkflowExecutionLocksByHolderGSI (PK workflowExecutionId, KEYS_ONLY); one row per concurrency lock (perAsset / perInputFile / perInputFileVersion) a running execution holds
        largeObjectCopyJobsStorageTable: dynamodb.Table; // PK jobId; TTL expiresAt; GSI WorkflowExecutionIdIndex (PK workflowExecutionId); large object copy job rows + workflow ingestion batch rows
        zipDownloadRequestsStorageTable: dynamodb.Table; // PK userId, SK requestId; TTL expiresAt; GSIs UserAssetIndex (PK userAssetKey, SK requestId, ALL) and AssetIndex (PK assetKey = databaseId#assetId, SK requestId, ALL); Download as Zip jobs, always deployed

        // Compliance tables
        complianceSchemaStorageTable: dynamodb.Table; // PK schemaName, SK internalVersion; GSIs DatabaseIdIndex, LatestVersionIndex (sparse PK latestVersion, SK schemaName — latest version of each schema, paged listing)
        complianceAssetStateStorageTable: dynamodb.Table; // PK databaseId, SK assetId; GSIs SchemaNameIndex, ComplianceStateIndex (PK complianceState, SK databaseId — paged quarantine list, overview state filter/counts), DatabaseAssetNameIndex (PK databaseId, SK assetNameSort — overview sort by name)
        complianceEvaluationStorageTable: dynamodb.Table; // PK evaluationId; GSIs AssetIndex, ExecutionIdIndex (PK executionId — pipeline-rule workflow callback), PipelineRuleWaitIndex (PK waitingWorkflowKey, SK waitingSince; sparse — pipeline rules waiting for a running execution of their workflow)
        complianceCascadeStorageTable: dynamodb.Table; // PK cascadeId (also per-parent pendingCascadeMarker:<db>:<asset> rows, no state); GSI StateIndex
        complianceAuditStorageTable: dynamodb.Table; // PK entryId; GSIs AssetIndex, EventTypeIndex, AuditByDateGSI (PK allListPartition — unfiltered newest-first listing), DatabaseIndex (PK databaseId, SK timestamp — one database's entries; the listing by database and the merged listing of a caller who may read only some databases)
    };
}
```

The `*ByDateGSI` indexes on the pipeline, workflow, and workflow-execution V2 tables and on the compliance audit table are partitioned on a constant `allListPartition` attribute, which is what makes the global (all-databases) list endpoints a query rather than a table scan. Every write path — including the data-migration transforms — must set that attribute, or the row is invisible to those lists. For the audit table every row is built by `common/compliance/auditRecord.py::build_audit_item`, which sets it; a guard test fails any `put_item` into that table that bypasses the builder.

**`authResources`** (defined in `authBuilder-nestedStack.ts`):

```typescript
interface authResources {
    roles: { unAuthenticatedRole: iam.Role };
    cognito: {
        userPool: cognito.UserPool;
        webClientUserPool: cognito.UserPoolClient;
        userPoolId: string;
        identityPoolId: string;
        webClientId: string;
    };
}
```

### **Workflow Execution Storage (V2 data model)**

Workflow executions use a workflow-keyed data model spread across 11 DynamoDB tables. The main execution row is keyed by a VAMS GUID (`executionId`), and asset/database linkage lives in the input tables rather than on the main row:

-   `workflowExecutionsStorageTableV2` — PK `workflowExecutionId`, SK `workflowDatabaseId:workflowId`; GSI `WorkflowExecutionsByWorkflowGSI` (PK `workflowDatabaseId:workflowId`, SK `executionStartDate`).
-   `pipelineExecutionsStorageTable` — PK `pipelineExecutionId`, SK `workflowExecutionId`; GSIs `PipelineExecByWorkflowExecGSI`, `PipelineExecChainGSI`, `PipelineExecEndStateGSI`.
-   `pipelineExecutionInputFilesStorageTable` — PK `pipelineExecutionId`, SK `databaseId:assetId:inputAssetFileKey`; GSI `InputFilesByAssetGSI`.
-   `pipelineExecutionInputMetadataStorageTable` — PK `pipelineExecutionId`, SK `databaseId:assetId:filePath`.
-   `pipelineExecutionInputConfigurationStorageTable` — PK `pipelineExecutionId`, SK `recordType`.
-   `pipelineExecutionOutputFilesStorageTable` — PK `pipelineExecutionId`, SK `fileType:relativeFilePath`.
-   `pipelineExecutionOutputMetadataStorageTable` — PK `pipelineExecutionId`, SK `targetFilePath:metadataKey`.
-   `pipelineExecutionOutputResultsStorageTable` — PK `pipelineExecutionId`, SK `relativeFilePath`.
-   `pipelineExecutionLogsStorageTable` — PK `pipelineExecutionId`, SK `logType`.
-   `workflowExecutionInputsStorageTable` — PK `workflowExecutionId`, SK `databaseId:assetId:inputAssetFileKey` (plus `#versionId` when the run resolved a version, so each file version is its own row; older rows carry no suffix); GSI `WorkflowExecInputsByAssetGSI` (PK `databaseId:assetId`, SK `executionStartDate`) backs the asset-scoped execution listing.
-   `workflowExecutionConfigurationStorageTable` — PK `workflowExecutionId`, SK `recordType`; GSI `WorkflowExecConfigByOutputAssetGSI` (PK `outputDatabaseId:outputAssetId`, SK `executionStartDate`; sparse — the partition attribute is written only for an asset-output run) backs the OUTPUT half of the asset-scoped execution listing. An asset's history is the union of this and `WorkflowExecInputsByAssetGSI`; every write path (including data migration) must set the attribute or those executions are absent from the index entirely.

The legacy `WorkflowExecutionsStorageTable` is retained intact as the migration read source.

**Trigger dispatcher alarms (#2843, mirrors `infra/CLAUDE.md`).** The file-upload trigger dispatcher's queue carries two alarms with no action, built in `buildWorkflowTriggerDispatchFunction` (`lib/lambdaBuilder/workflowFunctions.ts`): `<core stack name>-workflowTriggerDispatchQueueAge` (oldest message over 900 s for 2 periods) and `<core stack name>-workflowTriggerDispatchDlq` (any visible message). The dispatcher's metrics are in the namespace `VAMS/WorkflowTriggerDispatch`; the operator page is `docs/architecture/workflow-trigger-dispatch.md`. Pinned by `test/partition/eventSourceMappingGovCloudTags.test.ts`.

**Trigger exclusion lanes (#2844, mirrors `infra/CLAUDE.md`).** `common/triggerExclusions.ts` (core lane `CORE_TRIGGER_EXCLUSIONS`, ships empty), `common/addonTriggerExclusions.ts` (add-ons) and `common/customTriggerExclusions.ts` (forks) each list entries `{featureSwitch, workflowIds, capabilityIds}`; `featureSwitch` is a dotted path to a boolean in the deployment configuration. `VamsSchemaRegistration` resolves them against `Service.GetConfig()` and sends only its own workflow's entry as the custom resource property `triggerExclusionOverrides` (the ids while the switch is on, an empty list while it is off, which removes the exclusion on the next deploy). No entry for the workflow: no property and an unchanged `schemaHash`. Core names no capability. Pinned by `test/common/triggerExclusions.test.ts` and `test/pipelines/vamsSchemaRegistrationTriggerExclusions.test.ts`.

**Launch limits of shipped workflows (#2846, mirrors `infra/CLAUDE.md`).** `app.pipelines.usePreview3dThumbnail`, `useMediaPreviews` and `useSystemGenAiMetadata` each take `launchRate {perAssetPerMinute, perWorkflowPerMinute}` (whole numbers 0 to 6000, 0 or missing is unlimited; `normalizeLaunchRate` in `config.ts` fills and validates, the ConfigBuilder mirrors it as the `launch-rate-*` rules in `validation.ts`, and the templates and `defaults.ts` carry the 0 values). Their constructs pass the block to `VamsSchemaRegistration` (`launchRate`), which emits the custom resource property `launchRateOverride` (the positive fields only) and mixes it into `schemaHash` only when a limit is positive; the import then writes `systemConfig.launchRate` on the workflow on every deploy and removes it when none is set. System workflows stay read-only through the API. Core workflow code names no pipeline: the config side does. Pinned by `test/config/launchRateConfig.test.ts` and `test/pipelines/vamsSchemaRegistrationLaunchRate.test.ts`.

## 📋 **Development Workflow Checklist**

### **Phase 1: Pre-Implementation**

-   [ ] **Analyze Requirements**: Understand the new feature/infrastructure requirements
-   [ ] **Check Architecture**: Ensure the new feature fits existing nested stack patterns
-   [ ] **Plan Configuration**: Identify new configuration options needed
-   [ ] **Review Dependencies**: Check cross-stack dependencies and resource sharing
-   [ ] **Feature Switch Planning**: Determine if feature switches are needed

### **Phase 2: Configuration Design**

#### **Step 1: Configuration Interface Design**

-   [ ] **Add Configuration Types**: Add new interfaces to `ConfigPublic` in `config.ts`
-   [ ] **Add Feature Constants**: Add feature switches to `vamsAppFeatures.ts` (in a fork: `customAppFeatures.ts`, returned from `buildCustomResources()`)
-   [ ] **Add Validation Logic**: Include configuration validation in `getConfig()`
-   [ ] **Update Templates**: Update **all** configuration templates — `config.template.commercial.json`, `config.template.govcloud.json`, **and** `config.template.eusovereign.json` — plus the active `config.json`. A missed template silently falls back to `getConfig()` defaults and drops any operator-set value.

#### **Step 2: Service Helper Integration**

-   [ ] **Plan Resource Sharing**: Identify resources that need cross-stack access
-   [ ] **Update Service Helper**: Add new resource lookups to service helper
-   [ ] **Plan ARN Management**: Design how ARNs and endpoints will be shared
-   [ ] **SSM Parameter Strategy**: Plan SSM parameters for cross-stack references

### **Phase 3: Implementation**

#### **Step 3: Nested Stack Development**

-   [ ] **Choose Appropriate Stack**: Determine which nested stack to modify/create
-   [ ] **Follow Stack Patterns**: Use existing nested stack patterns and interfaces
-   [ ] **Implement Resource Logic**: Create AWS resources following VAMS patterns
-   [ ] **Add Cross-Stack Exports**: Export necessary resources for other stacks
-   [ ] **Handle Dependencies**: Properly manage stack dependencies

#### **Step 4: Core Stack Integration**

-   [ ] **Update Core Stack**: Integrate new nested stack into core orchestration
-   [ ] **Add Feature Logic**: Implement feature switch logic in core stack
-   [ ] **Configure Dependencies**: Set up proper stack dependency chains
-   [ ] **Add Outputs**: Create CloudFormation outputs for important resources

#### **Step 5: Security and Compliance**

-   [ ] **CDK Nag Compliance**: Ensure all resources pass CDK Nag security checks
-   [ ] **Add Suppressions**: Add justified suppressions with detailed reasons
-   [ ] **IAM Least Privilege**: Follow least privilege principles for IAM roles
-   [ ] **Encryption Standards**: Use KMS encryption where appropriate

### **Phase 4: Quality Assurance**

#### **Step 6: Testing**

-   [ ] **Write Unit Tests**: Create CDK unit tests for new constructs
-   [ ] **Test Configuration**: Test different configuration combinations
-   [ ] **Test Dependencies**: Verify stack dependency resolution
-   [ ] **Test Deployment**: Deploy to test environment and verify functionality
-   [ ] **Test Feature Switches**: Verify feature switches work correctly
-   [ ] **Add a T1 synth assertion for anything partition-, distribution-, or VPC-sensitive** (see below)
-   [ ] **Label a temporary test** — a test proving one specific change landed (a removed construct, a
        deleted suppression entry, a renamed export) carries a `TEMPORARY-TEST` token in a comment directly
        above its `it(...)`, naming what it pins. Jest has no marker system, so release cleanup finds them
        with `grep -rn "TEMPORARY-TEST" infra/test`.

        Most absence assertions in `infra/test` are **not** temporary and must not be labelled or removed:
        a weaker TLS policy, an `arn:aws:s3:::*` wildcard, a `cdk-nag` suppression hiding a finding, a
        HuggingFace token reaching a synthesized template, `'unsafe-inline'` in the base CSP. Each forbids
        something a future edit could plausibly write, so each guard can still fire.

        The shortcut "the forbidden literal appears nowhere in the source, so the test is spent" is
        **wrong** — a forbid-forever guardrail also has zero occurrences, and that absence is the guard
        working. Full criterion: root `CLAUDE.md` Rule 13; Claude Code counterpart: `infra/CLAUDE.md`.

##### **The T1 tier: synth assertions across all three config templates**

`infra/test/support/templateSynth.ts` synthesizes the whole app from
`config.template.{commercial,govcloud,eusovereign}.json` and exposes every emitted nested template. This is
the **only** validation GovCloud and the EU Sovereign Cloud get, because no environment exists for either — a
partition defect otherwise ships and surfaces as a `CREATE_FAILED` mid-deploy, rolling back the core stack.

```typescript
const s = synthTemplate("govcloud");
const withTags = s.ofType("AWS::Lambda::EventSourceMapping").filter((m) => "Tags" in m.properties);
expectAbsent("EventSourceMapping with Tags", withTags, {
    description: "govcloud emits mappings at all",
    count: s.ofType("AWS::Lambda::EventSourceMapping").length,
});
```

Six rules for writing one:

1. **`expectAbsent()` requires a positive control.** A negative assertion on a restricted partition is
   satisfied equally by correct behaviour and by a template that emitted nothing. The control is a required
   argument so it cannot be forgotten.
2. **Docker is not needed, but avoiding it takes three steps, and `newTestApp()` performs all three.**
   `lambdaLayersBuilder-nestedStack.ts:36` calls `cdk.DockerImage.fromBuild()` as an _eager argument_ to
   `bundling.image`, so it runs before CDK consults its bundling-skip logic. `aws:cdk:bundling-stacks: []`
   alone does **not** avoid the docker build; the harness also stubs the static. The third is
   `aws:cdk:disable-asset-staging`, which stops CDK copying assets into the assembly: staging copies ~280 MB
   of Lambda code and layer zips per full synth that no template assertion reads -- hashes are computed from
   the source, and a jest-driven synth emits no `aws:asset:path` metadata (that needs
   `aws:cdk:enable-asset-metadata`, which only the CDK CLI injects), so the templates are identical either
   way, proved by diffing two synths per setting. What the copy did do was fail under parallel workers
   (`UNKNOWN: unknown error, copyfile` on a layer zip) and slow teardown until jest force-exited a worker.
   `harnessGuards.test.ts` fails any file that constructs `cdk.App` directly, so every file gets all three.
3. **Assert over the assembly, not one stack.** VAMS puts nearly everything in nested stacks, so
   `Template.fromStack(root)` sees ~17 resources out of ~600.
4. **Flatten `Fn::Join` before matching a property value.** A raw substring search finds the literal prefix
   and then a token boundary, so the assertion passes while checking nothing. Use `SynthResult.flatten()`.
5. **Enabling `useSplatToolbox` requires `useCodeBuild: true`.** Splat is the only one of the seventeen
   pipeline Dockerfiles that is **not in the repository** (recompute as
   `git ls-files backendPipelines | grep -c Dockerfile` tracked files plus the one gitignored splat file;
   an on-disk `find` over-counts whenever a sync has left the splat file behind) —
   `backendPipelines/3dRecon/splatToolbox/container/.gitignore` ignores `Dockerfile` under "Pipeline Source
   Download Ignore", because it arrives from an upstream sync. With the flag false,
   `batch-gpu-pipeline.ts:179` takes the `AssetImage.fromAsset(..., {file: dockerfileName})` branch, which
   resolves that path when the construct is built — before any bundling-skip logic, so rule 2's Docker stub
   does not help — and a fresh checkout has no such file. That makes it a **CI-only failure**: locally a
   previous sync left the file behind and the synth succeeds, so the same commit is green on a developer
   machine and red on a runner with `«CannotFindFile»` pointing at `addContainer` rather than at the config.
   `templateSynth.ts` now refuses the configuration up front (`assertNoUntrackedDockerAsset`) so it fails
   locally too, and it checks the CONFIG rather than whether the file happens to be present — a presence
   check passes on any machine that synthesized splat recently, which is the trap itself. Setting the flag
   changes nothing a subnet, endpoint or Batch assertion looks at: the public/private subnet condition
   (`vpcBuilder-nestedStack.ts:348`) and `needsEcsPrivate` (`:750`) both key on `useSplatToolbox.enabled`
   alone, and only the image source moves.
6. **The worker pool is bounded in `jest.config.js`** (`maxWorkers`, lower again under `CI`), with
   `workerIdleMemoryLimit` recycling a worker whose heap grew across files. Jest's default is one worker per
   core minus one, and 72 files synthesize the whole app, so a 32-core host ran 31 concurrent full synths: one
   file measured at 66 s alone took 768 s in such a run, and three full runs with no source change gave 14, 0
   and 1 failures. Pinned by `test/support/testAppAssetStaging.test.ts`. A red full run on a heavy suite that
   passes alone was this contention, not a regression -- re-run the named suite alone before attributing it.

The harness resets `s3AssetBucketRecords` between synths — it is a module-level mutable array with no reset,
so a second synth in the same process otherwise fails with `There is already a Construct with name
'bucketSyncCreated--<previous stack name>--...'`. **Any new module-level registry must be reset there too**,
or the second template silently inherits the first one's state.

**Each configuration is synthesized once per `jest` run** (`infra/test/support/synthCache.ts`): a per-run
directory shared by all workers holds each result, keyed by a hash of the template name, the WAF ARNs and the
full configuration after `mutate`. The key covers the configuration only. A file that mocks any `fs` function
never shares (detected automatically); a file that mocks or spies on anything else the synth reads, or needs a
fresh synth in its own process, passes `sharedCache: false`.
`VAMS_SYNTH_CACHE=off` disables it; `VAMS_SYNTH_CACHE=verify` re-synthesizes on every hit and fails on a
difference. A once-per-stack guard in `lib/` keys on the `Stack` object (a `WeakSet<Stack>`), never on
`node.addr` or the stack name, which a second app in the same process repeats. A test that compares two
synths resource by resource compares a nested stack resource's `Parameters` by name and value, not by key
order: that order follows the process's CDK token counter, so it moves with the synths that ran before
(`comparable()` in `infra/test/addon/edh/edhRootKeySync.test.ts`).

**Jest compiles transpile-only** (`isolatedModules` in `infra/tsconfig.json`), so a type error does not fail
`npm test`. Run `npm run typecheck` in `infra/` before pushing; the CI `infra-typecheck` job runs it.

#### **Step 7: Documentation**

-   [ ] **Update Configuration Reference**: Document new config options in `documentation/docusaurus-site/docs/deployment/configuration-reference.md`
-   [ ] **Update Architecture Docs**: Update `documentation/docusaurus-site/docs/architecture/` pages if architecture changes
-   [ ] **Reassess CIDR and IP Planning**: If the change adds or changes a VPC-attached resource (interface endpoint, Lambda VPC placement, AWS Batch/Amazon ECS/Amazon EKS compute environment, Amazon EFS mount target, load balancer, OpenSearch domain, add-on placement), update "CIDR and IP Address Planning" in `documentation/docusaurus-site/docs/architecture/networking.md` and the IP-address column of the Subnet Requirements table in `documentation/docusaurus-site/docs/deployment/configuration-reference.md`
-   [ ] **Update Features Page**: Add new features to `documentation/docusaurus-site/docs/overview/features.md`
-   [ ] **Update API Docs**: If new API endpoints, update `documentation/docusaurus-site/docs/api/` and `documentation/VAMS_API.yaml`
-   [ ] **Update Pipeline Docs**: If new pipeline, create page in `documentation/docusaurus-site/docs/pipelines/` and update `sidebars.ts`
-   [ ] **Add Code Comments**: Include comprehensive inline documentation
-   [ ] **Update README**: Update main `README.md` if needed

#### **Step 8: Validation**

-   [ ] **CDK Synth**: Ensure `npx cdk synth` completes without errors
-   [ ] **CDK Diff**: Review changes with `npx cdk diff` before deployment
-   [ ] **Security Review**: Complete security review of new resources
-   [ ] **Performance Impact**: Assess performance impact of changes

## 🔧 **Implementation Standards** (numbered "Standard N"; the Mandatory Rules below keep "Rule N")

### **Configuration Management**

#### **Standard 1: All Features Must Be Configurable**

```typescript
// ✅ CORRECT - Add to ConfigPublic interface
export interface ConfigPublic {
    app: {
        newFeature: {
            enabled: boolean;
            optionalSetting: string;
            advancedOptions: {
                setting1: number;
                setting2: boolean;
            };
        };
        // assetBuckets: createNewBucket, defaultNewBucketSyncDatabaseId, useS3TransferAcceleration (created default + auxiliary bucket; commercial partition only; default false),
        // useS3TransferAcceleration rules: validateS3TransferAcceleration() (booleans only; the VPC-endpoint rule applies only when
        // the created or auxiliary bucket is accelerated); ACCELERATE_ALLOWS_IP_RANGE_RESTRICTION in config.ts and ConfigBuilder
        // validation.ts decides IP ranges together; docs deployment/s3-transfer-acceleration.md
        // assetLayout / autoCreateAssets / autoCreateDatabases on the created bucket and each external entry (#1979):
        // validateAssetLayouts() (ConfigBuilder rules assetbucket-layout-value, assetbucket-auto-create-databases-layout);
        // an unset assetLayout stays unset and assetLayoutOf() resolves it per registration to {databaseId}/{assetId}
        // (layoutExplicit false), so derived.ts mirrors nothing; the populator writes it only on a row it creates,
        // refuses a new default-layout row on a prefix that holds objects (ListObjectVersions MaxKeys 1) and holds
        // s3:ListBucketVersions on the registered bucket ARNs only (listBucketVersionsStatements(), s3:prefix conditions
        // except for a root registration); output AssetBucketLayoutWarnings
        // externalAssetBuckets (bucketArn, baseAssetsPrefix, defaultSyncDatabaseId,
        // optional bucketAccountId/bucketRegion/bucketKmsKeyArn; bucketArn must be exactly
        // arn:<partition>:s3:::<name> with no * or ?, key prefix or path, and a 3-63 character legacy-charset name the CDK
        // bucket import accepts: EXTERNAL_BUCKET_ARN_PATTERN / assertExternalBucketArnShape(), mirrored as ConfigBuilder rule
        // externalbucket-arn-shape, #1650),
        // presignedUrlNetworkRestrictions (allowedIpRanges/allowedVpceIds; mutually exclusive;
        // non-empty list adds a presigned-only bucket policy Deny to the created asset + auxiliary buckets)
        // pipelines.useMediaPreviews: {enabled, autoRegisterAutoTriggerOnFileUpload, downscaleSelfPreviewableImages}, a sibling of
        // usePreview3dThumbnail. The thumbnail container deploys when either is enabled; the flags only choose the registered
        // workflows. A missing block or key is off; booleans only; the trigger and the option need enabled.
        // pipelines.externalPipelineBridges: [{accountId, roleArnPattern, invokeTargets?}] — one
        // events:PutEvents statement per entry on the orchestration bus resource policy (bridge account
        // root + aws:PrincipalArn condition on the pattern) and the exact invokeTargets ARNs on the shared
        // workflow role; validateExternalPipelineBridges() rejects any other wildcard
        // pipelines.executionLogReadPrefixes: string[] of /aws/<service>/... log-group names used verbatim
        // as the executionLogs log-read resources (trailing * = prefix); default
        // DEFAULT_EXECUTION_LOG_READ_PREFIXES; validateExecutionLogReadPrefixes() rejects *, / and
        // anything outside /aws/
        // auditLogging.recordReads: boolean; absent block or key -> true (resolveAuditLoggingConfig),
        // a non-boolean throws a Configuration Error; globalLambdaEnvironmentsAndPermissions passes it
        // to every Lambda as AUDIT_RECORD_READS, and the backend records reads unless it is "false"
    };
}

// ✅ CORRECT - Add validation in getConfig()
if (config.app.newFeature.enabled && !config.app.newFeature.optionalSetting) {
    throw new Error("Configuration Error: newFeature requires optionalSetting when enabled");
}

// ❌ INCORRECT - Don't hardcode feature enablement
const featureEnabled = true; // BAD - should be configurable
```

#### **Standard 2: Feature Switches Must Be Defined**

New features get a switch in `vamsAppFeatures.ts` and are gated by config in the core stack. The one accepted carve-out (root `CLAUDE.md` Rule 6): a feature that is inert until an operator configures it at runtime — none of its behavior applies until a record is written through its own API (an event-driven Lambda of the feature may run per event and no-op without that record, or keep the feature's own change bookkeeping current at no more than one write per change, so that bookkeeping is already correct when the record is written), nothing beyond idle storage, those invocations and that bookkeeping is billed, the core requests the feature observes cost exactly what they cost without it, and access is governed by Casbin like every other route — may deploy without a switch. Compliance is the example: its tables, Lambdas, the trigger's queue and `/compliance/*` routes always deploy; the trigger consumes the indexer topics through its own queue, records each metadata or link change on the asset row (one conditional UpdateItem per change, in every database, bound or not), removes a permanently deleted asset's compliance record, registers a new asset of a bound database, and evaluates nothing without a binding; the workflow callback no-ops without one. The metadata and link requests themselves do no compliance work, so no compliance behavior applies until a schema is bound. The metadata and link stamps are also written in unbound databases, which is the contract above; the asset-row write they make is one more asset-table stream record per change, so the trigger runs once more (and does nothing without a binding). The search deployment does not reindex for it: the asset table streams both images, the stream relay (`handlers/indexing/snsQueuing.py`) flags a MODIFY that changed only the stamp attributes (`PROVENANCE_STAMP_ATTRIBUTES` in `common/assetProvenance.py`) with `vamsProvenanceOnly`, and the OpenSearch and Garnet asset indexers skip a flagged record, while the compliance trigger still receives it because that MODIFY is what starts an evaluation. A writer that adds an attribute to the stamp adds it to `PROVENANCE_STAMP_ATTRIBUTES` (a parity test fails otherwise); any doubtful record stays unflagged and is reindexed as before. A feature that does work on its own (a poller, a scheduled job, an event consumer that acts on every event) does not qualify. Four are recorded core carve-outs (compliance and the large object copy engine, owner, 2026-11-29; the Asset Data Catalog tables, maintainer, 2026-12-17; the core Jobs framework, owner, 2026-12-31): compliance, which deploys without a switch under the inert-until-configured rule above, and the large object copy engine (its state machine, jobs table and handler), which always deploys because it is part of the file write path and does work only when a workflow output over 1 GiB or an API upload over 5 GiB needs it. The third is the two Asset Data Catalog state tables, `AssetDataCatalogStateStorageTable` and `AssetDataCatalogQueryStorageTable` (resource keys `dynamoTables/assetDataCatalogStateStorage` and `dynamoTables/assetDataCatalogQueryStorage`): the core storage stack builds them in every deployment, with the add-on on or off, because their records must survive turning the add-on off and on (a re-enable re-registers each asset from the kept records instead of rebuilding every asset). With the add-on off that is two retained, KMS-encrypted on-demand tables with no stream and nothing else; core only creates and names them and no core code reads or grants them (`addonCoreSeparation.test.ts` allows the catalog name only on those lines). Another add-on table does not go into core without a maintainer decision. The fourth is the core Jobs framework (owner decision 2026-12-31: the `JobsStorageTable`, the `jobsService` function and the `/jobs` routes deploy in every deployment). Jobs is inert until a kind registers: with no kind registered (no core or fork kind in its lane and every add-on kind's switch off), `GET /jobs` lists nothing and `POST /jobs` is a `404` for every kind, it has no trigger, stream or schedule, no core request observes it, and Casbin governs every route. That is the inert-until-configured reading with one difference worth stating: what makes it active is a kind registered in code (a core, add-on or fork lane), not a record an operator writes through its API. An add-on's kind keeps the add-on's own switch: it is registered only while that switch is listed in `ADDON_FEATURES_ENABLED` on the jobs function, and an absent variable means none is on. The carve-out ends for any kind that does work on its own, which belongs to that kind's own feature switch. Audit log search has a switch, on by default (owner decision 2026-11-18, root `CLAUDE.md` Rule 6): `app.auditLogging.search.enabled` (`VAMS_APP_FEATURES.AUDITLOGSEARCH`), off in the EU Sovereign template because Amazon CloudWatch Logs Insights is not available there, and refused as `true` in `aws-eusc`. Off removes the search capability only (`/audit/*` routes, the Lambda, `AuditLogQueriesStorageTable`, the web page, CLI commands and MCP tools, and the ApiBuilder3 stack when run-time bucket registration is off too); audit recording, the `auditLog` object type and the admin's seeded constraint stay. Its routes carry `ApiRoute.addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH` and the core stack adds `AUDITLOGSEARCH` to `ADDON_FEATURES_ENABLED`, so the route listings and allowed-route checks leave them out when off. Run-time bucket registration (`app.assetBuckets.runtimeRegistration.enabled`, off by default, `VAMS_APP_FEATURES.RUNTIMEBUCKETS`) is gated the same way: its `/buckets/register` and `/buckets/{bucketId}` routes carry `ApiRoute.addon_feature=CORE_FEATURE_RUNTIME_BUCKETS`, its Lambda is built in ApiBuilder3 only with the switch on (ApiBuilder3 is built when either switch is on), and the core stack adds `RUNTIMEBUCKETS` to `ADDON_FEATURES_ENABLED`; `GET /buckets` is not under the switch. Its web page, **Bucket Management** (`#/buckets`), is a recorded read-only carve-out (maintainer decision, 2026-12-22): the route and navigation link deploy without the switch and list the registrations read-only, and every action on the page carries `featuresEnabledRestriction: [RUNTIMEBUCKETS]`. Do not gate the page itself. The core Jobs framework is a further recorded carve-out (owner decision 2026-12-31): its table, the `jobsService` function and the `/jobs` routes deploy in every deployment and are inert until a job kind registers in code (a core, add-on or fork lane): with none registered it does nothing, and it has no trigger, stream or schedule. An add-on's kind keeps the add-on's own switch: it is registered only while that switch is listed in `ADDON_FEATURES_ENABLED` on the jobs function, and an absent variable means none is on.

```typescript
// ✅ CORRECT - Add to vamsAppFeatures.ts
export enum VAMS_APP_FEATURES {
    GOVCLOUD = "GOVCLOUD",
    LOCATIONSERVICES = "LOCATIONSERVICES",
    NEW_FEATURE = "NEW_FEATURE", // Add new features here
}

// ✅ CORRECT - Use in core stack
if (props.config.app.newFeature.enabled) {
    this.enabledFeatures.push(VAMS_APP_FEATURES.NEW_FEATURE);
}
```

In a fork, the switch goes in `infra/common/customAppFeatures.ts` (`CUSTOM_APP_FEATURES`) and is returned from `buildCustomResources()` (`lib/nestedStacks/custom/customResources.ts`), gated on the fork's settings in `infra/config/custom/customConfig.json`. `vamsAppFeatures.ts` stays core-owned and add-on switches go in `addonAppFeatures.ts`; a core or add-on value returned from the custom stack fails synth. Permission object types for fork or add-on entities are backend constants (`backend/backend/custom/customConstants.py`, `common/addonConstants.py`); a fork type gets no seeded constraint: never extend the `dynamodb-authdefaults-*` constructs for one. An add-on may seed constraints for its own types while it is enabled, through `lib/nestedStacks/addon/addonDefaultConstraints.ts` (see the add-on lanes table).

### **Nested Stack Implementation Standards**

#### **Standard 3: Follow Nested Stack Patterns**

```typescript
// ✅ CORRECT - Nested stack interface pattern
export interface NewFeatureNestedStackProps {
    config: Config.Config;
    storageResources: StorageResources;
    vpc?: ec2.IVpc;
    subnets?: ec2.ISubnet[];
}

// ✅ CORRECT - Nested stack implementation
export class NewFeatureNestedStack extends cdk.NestedStack {
    public readonly newFeatureResources: NewFeatureResources;

    constructor(scope: Construct, id: string, props: NewFeatureNestedStackProps) {
        super(scope, id);

        // Feature-specific resource creation
        this.newFeatureResources = this.createResources(props);
    }

    private createResources(props: NewFeatureNestedStackProps): NewFeatureResources {
        // Implementation details
    }
}
```

#### **Standard 4: Resource Sharing Through Interfaces**

```typescript
// ✅ CORRECT - Define resource interfaces
export interface NewFeatureResources {
    lambda: lambda.Function;
    table: dynamodb.Table;
    role: iam.Role;
}

// ✅ CORRECT - Export resources for cross-stack access
export class NewFeatureNestedStack extends cdk.NestedStack {
    public readonly newFeatureResources: NewFeatureResources;

    // Make resources available to other stacks
}
```

### **Service Helper Integration Standards**

#### **Standard 5: Use Service Helper for Cross-Stack Resources**

```typescript
// ✅ CORRECT - Add to service helper
export class ServiceHelper {
    public static getNewFeatureArn(): string {
        return this.getSSMParameter("/vams/newfeature/arn");
    }

    public static setNewFeatureArn(arn: string): void {
        this.setSSMParameter("/vams/newfeature/arn", arn);
    }
}

// ✅ CORRECT - Use in nested stacks
const newFeatureArn = ServiceHelper.getNewFeatureArn();
```

### **Security and Compliance Standards**

#### **IAM Role Aspects (Role Names and Permissions Boundary)**

`IamRoleTransform` (`infra/lib/aspects/iam-role-transform.aspect.ts`, configured from `cdk.json` `environments.aws`) overrides `RoleName` on every core-stack role, nested stacks included; changing the name formula replaces every role. The REST API Deployment's logical id includes the authorizer invoke role's name (`addAuthorizerInvokeRoleToDeployment` in `rest-api-gateway-construct.ts`), so a rename also moves the stage to a new deployment that names the new role (#1210; tests: `infra/test/api/deploymentAuthorizerInvokeRole.test.ts`, `infra/test/api/t1RestApiDeploymentLogicalId.test.ts`). When `PermissionBoundaryArn` is non-empty, `IamRoleTransform.applyPermissionsBoundary(app, arn)` sets `PermissionsBoundary` on every role in the app without touching names, and a validation hook also bounds the roles CDK adds during prepare (cross-Region export reader/writer providers). An unbounded role left in a nested stack fails synth. An empty ARN leaves `PermissionsBoundary` untouched; never set it to `NO_VALUE`. `getConfig()` validates the ARN shape and partition (`validatePermissionBoundaryArn`). Tests: `infra/test/security/iamPermissionsBoundary.test.ts`.

#### **Lambda Network Interface Permissions While the VPC Exists**

CDK attaches `AWSLambdaVPCAccessExecutionRole` to a function's role only while the function has a `vpc`, so an update that takes a function out of the VPC (`app.useGlobalVpc.useForAllLambdas` turned off, or a rolled-back update that turned it on) detaches the policy before AWS Lambda deletes the function's network interfaces; the delete is denied, Lambda does not retry it, and the orphaned interfaces block deleting the old security groups and the subnets (#1347). `LambdaVpcEniPermissionsAspect` (`infra/lib/aspects/lambda-vpc-eni-permissions.aspect.ts`, added in `core-stack.ts` at `AspectPriority.MUTATING` only when `app.useGlobalVpc.enabled`) attaches the policy to the role of every `lambda.Function` in the core stack, in the VPC or not, and attaches to the role of each function outside the VPC one inline policy per stack (`AWS::IAM::Policy` `LambdaEniChangesDeniedToFunctionCode`) whose only statement denies the four network interface changes to calls carrying `lambda:SourceFunctionArn`, which Lambda adds to function code's credentials and not to its own interface calls. It is inline because VAMS creates no customer managed policy of its own (#1499), and separate from each role's default policy so CDK's overflow split is unchanged and the aspect adds no `AWS::IAM::ManagedPolicy`, overflow included. It is attached with `role.attachInlinePolicy`, so with pre-created roles (`app.iamRoleConfig.useCustomVamsStackRoles`) the aspect emits nothing for them: the managed policy and the Deny go into the IAM policy report. A new function needs nothing for this; do not attach the policy per function. A function whose AwsSolutions-IAM4 suppression is scoped with `appliesTo` instead of `suppressCdkNagLambda` (every CodeBuild build trigger, its `cr.Provider` and the EDH Workstations image build) names `NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY` and adds the entry `NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC` (`infra/lib/helper/security.ts`) for `AWSLambdaVPCAccessExecutionRole`, with its own reason, both through `addIamNagSuppressions` so they are written on the roles only; a scoped entry without it fails the synth whenever the VPC is on, and an unscoped one hides the policy behind a reason that does not name it. Turning `app.useGlobalVpc.enabled` off removes the aspect in the same update, so that transition takes the two updates the troubleshooting guide describes. Tests: `infra/test/security/lambdaVpcEniPermissions.test.ts`, `infra/test/pipelines/videoSopBomSynthNag.test.ts`, `infra/test/pipelines/codeBuildTriggerSynthNag.test.ts` (mirrors `infra/CLAUDE.md` "IAM aspects").

#### **CloudWatch Logs Resource Policies: Log-Group Scoped Only**

An account holds at most 10 account-level CloudWatch Logs resource policies per Region (hard limit), so one per stack caps how many VAMS deployments fit in a Region (#1266). `aws-events-targets` `CloudWatchLogGroup`, `logs.LogGroup.addToResourcePolicy()`, `logs.ResourcePolicy` and a `putResourcePolicy` custom resource each create one; do not use them. Grant the service through the log group's own policy; the OpenSearch domain's slow and application logs do the same: no `logging` prop on the CDK `Domain`, three explicit log groups and `logPublishingOptions` on the `CfnDomain`, #1287 (mirrors `infra/CLAUDE.md` anti-pattern 14):

```typescript
// ✅ CORRECT - log-group-scoped policy; the log group name is a literal, not a Ref to itself (circular)
(logGroup.node.defaultChild as logs.CfnLogGroup).resourcePolicyDocument = new iam.PolicyDocument({
    statements: [
        new iam.PolicyStatement({
            principals: [Service("EVENTS").Principal],
            actions: ["logs:CreateLogStream", "logs:PutLogEvents"],
            resources: [`${logGroupArn}:*`],
            conditions: {
                StringEquals: { "aws:SourceAccount": stack.account },
                ArnLike: { "aws:SourceArn": ruleArnPatternOnThisDeploymentsBus },
            },
        }),
    ],
});
rule.addTarget({ bind: () => ({ arn: logGroupArn }) });

// ❌ INCORRECT - adds a Custom::CloudwatchLogResourcePolicy (account-level) per stack
rule.addTarget(new targets.CloudWatchLogGroup(logGroup));
```

The worked example is the orchestration bus audit rule in `storageBuilder-nestedStack.ts`, pinned by `infra/test/storage/orchestrationBusAuditLogPolicy.test.ts`. The CDK OpenSearch `Domain` still creates one account-level policy per provisioned domain for its logs.

#### **Standard 6: CDK Nag Compliance Required**

```typescript
// ✅ CORRECT - Add justified suppressions. IAM4/IAM5 go through addIamNagSuppressions
// (lib/helper/security.ts), which writes them only on the IAM resources under the scope that
// the rule reads.
addIamNagSuppressions(myFunction, [
    {
        id: "AwsSolutions-IAM5",
        reason: "Index ARNs of one named table: a table grant covers its global secondary indexes.",
        appliesTo: [{ regex: "/^Resource::<.*Table.*\\.Arn>/index/\\*$/g" }],
    },
]);

// ❌ INCORRECT - Don't suppress without justification
NagSuppressions.addResourceSuppressions(myResource, [
    { id: "AwsSolutions-IAM5", reason: "Suppressed" }, // BAD - no justification
]);

// ❌ INCORRECT - applyToChildren copies an IAM suppression onto every resource under the scope
// (the function, its security group, its permissions; for a pipeline construct every function, job
// definition and log group), which cdk-nag never reads there and which counts against the
// 1,000,000-byte template limit (#1647, #2229)
NagSuppressions.addResourceSuppressions(myFunction, [iamSuppression], true);

// ✅ CORRECT - a role's default policy, by path, goes through addRoleDefaultPolicySuppressionsByPath,
// which skips a pre-created role (app.iamRoleConfig.useCustomVamsStackRoles): it has no default policy
addRoleDefaultPolicySuppressionsByPath(
    Stack.of(this),
    `/${this.toString()}/MyProcessing-StateMachine/Role/DefaultPolicy/Resource`,
    [iamSuppression],
    true
);

// ❌ INCORRECT - with pre-created roles the path matches nothing and cdk-nag stops the synth (#2170)
NagSuppressions.addResourceSuppressionsByPath(
    Stack.of(this),
    defaultPolicyPath,
    [iamSuppression],
    true
);
```

#### **Standard 7: Encryption Standards**

```typescript
// ✅ CORRECT - Choose the encryption type from the shared key
const kmsKey = storageResources.encryption.kmsKey;
const table = new dynamodb.Table(this, "MyTable", {
    encryption: kmsKey
        ? dynamodb.TableEncryption.CUSTOMER_MANAGED
        : dynamodb.TableEncryption.AWS_MANAGED,
    encryptionKey: kmsKey,
});

// ✅ CORRECT - S3 bucket encryption, chosen the same way
const bucket = new s3.Bucket(this, "MyBucket", {
    encryption: kmsKey ? s3.BucketEncryption.KMS : s3.BucketEncryption.S3_MANAGED,
    encryptionKey: kmsKey,
    bucketKeyEnabled: kmsKey ? true : false,
});

// ❌ INCORRECT - with the CMK off, CDK creates a new customer managed key for this resource and retains it
const bucket = new s3.Bucket(this, "MyBucket", {
    encryption: s3.BucketEncryption.KMS,
    encryptionKey: storageResources.encryption.kmsKey,
});
```

Inside the storage nested stack, spread `dynamodbDefaultProps` or `s3DefaultProps` instead. They choose on
`config.app.useKmsCmkEncryption.enabled`, which is the same choice: the key is defined exactly when the flag
is on.

**Every resource that supports encryption at rest takes the shared key.** It is `undefined` when
`config.app.useKmsCmkEncryption.enabled` is false. Log groups (`encryptionKey`), EFS file systems
(`encrypted: true` plus `kmsKey`) and secrets (`encryptionKey`, imported by ARN as below) have no encryption
type to choose; they take the key and fall back to their service default without it. DynamoDB tables
(`encryption` + `encryptionKey`), S3 buckets (the same, plus `bucketKeyEnabled`) and SQS queues
(`encryption` + `encryptionMasterKey`) choose the encryption type from the key, as above; without it they use
`AWS_MANAGED`, `S3_MANAGED` (no bucket key) and `SQS_MANAGED`. SNS topics take it as `masterKey` and have no
server-side encryption without it. ECR repositories take `encryption: kmsKey ? KMS : AES_256` with the key
imported by ARN (Amazon ECR creates its own grants on it, so the build and pull roles need no key permission).
Given `KMS` and no key, CDK creates no key for a repository, which then uses the AWS managed `aws/ecr` key
instead of the VAMS key. A repository's encryption is immutable, so changing it replaces the repository, and
AWS CloudFormation cannot replace an explicitly named resource under the same name: a custom `repositoryName`
must change with the encryption (the coordinate transform, Video SOP/BOM and CAD STEP agent repositories add `-kms`), and a CodeBuild build
trigger that does not wait for the image carries the repository URI as a property, so the replacement re-fires
the build into the new repository.

```typescript
// ✅ CORRECT - ECR repository, key imported by ARN; an explicit name follows the encryption
const encryptionKey = props.storageResources.encryption.kmsKey
    ? kms.Key.fromKeyArn(this, "MyEcrKmsKeyRef", props.storageResources.encryption.kmsKey.keyArn)
    : undefined;
const repository = new ecr.Repository(this, "MyRepo", {
    repositoryName: ["my-repo", ...(encryptionKey ? ["kms"] : [])].join("-"),
    encryption: encryptionKey ? ecr.RepositoryEncryption.KMS : ecr.RepositoryEncryption.AES_256,
    encryptionKey,
});
```

```typescript
// ✅ CORRECT - CloudWatch log group
const logGroup = new logs.LogGroup(this, "MyLogGroup", {
    encryptionKey: props.storageResources.encryption.kmsKey,
    retention: logs.RetentionDays.ONE_YEAR,
});

// ✅ CORRECT - EFS file system (see trap 1 below before changing an existing one)
const fileSystem = new efs.FileSystem(this, "MyEfs", {
    vpc: props.vpc,
    encrypted: true,
    kmsKey: props.storageResources.encryption.kmsKey,
});

// ❌ INCORRECT - key object on a secret; see trap 2
const secret = new secretsmanager.Secret(this, "MySecret", {
    encryptionKey: props.storageResources.encryption.kmsKey,
});
secret.grantRead(someRoleInThisNestedStack); // writes the role into the KEY's resource policy

// ✅ CORRECT - import by ARN so derived grants stay on the grantee
const secret = new secretsmanager.Secret(this, "MySecret", {
    encryptionKey: props.storageResources.encryption.kmsKey
        ? kms.Key.fromKeyArn(
              this,
              "MySecretKmsKeyRef",
              props.storageResources.encryption.kmsKey.keyArn
          )
        : undefined,
});
```

Four traps, each of which passes `cdk synth` and fails later:

1. **`AWS::EFS::FileSystem` `KmsKeyId` requires REPLACEMENT.** Adding or changing it on an existing file system makes
   AWS CloudFormation create an empty replacement and delete the original, which VAMS declares
   `RemovalPolicy.DESTROY` and therefore does not retain. Treat it as a breaking change: record it in
   `CHANGELOG.md` and the upgrade guide. Log groups and secrets update in place.
2. **Passing the key OBJECT where CDK derives grants creates a circular stack dependency.** `Key.grant()`
   writes the grantee into the key's resource policy, so the storage nested stack that owns the key ends up
   consuming an output of the grantee's stack while that stack consumes storage. AWS CloudFormation rejects
   the changeset with `Circular dependency between resources`. Import the key by ARN, as shown above.
3. **A root-stack resource cannot consume the key at all**, because the key lives in a nested stack. The AWS
   CloudTrail log group is the case in the tree and stays on the AWS-managed key, along with the VPC flow
   log group (its stack precedes storage) and the provisioned OpenSearch domain log groups (created by the
   service, not VAMS).
4. **A policy attached to a role from outside it does not order a custom resource that runs as the role.** The
   provider function depends only on the role and its default policy (where `addToRolePolicy` grants land), so a
   separate `iam.Policy` attached with `role.attachInlinePolicy()` is created in parallel, and on the update that
   turns the CMK on the custom resource fails with `kms:Decrypt` access denied. Keep a reference to the policy and
   call `node.addDependency(policy)` on each custom resource (or the construct holding them), as the auth-defaults
   and metadata-schema seeds do.

Verify before deploying: a cycle is invisible to `cdk synth` and appears only at changeset creation. Synth
and confirm the storage nested stack takes no parameter fed from another nested stack's output. Regression
coverage: `infra/test/security/inPlaceUpdateSafety.test.ts`, `infra/test/pipelines/codeBuildEcrEncryption.test.ts`
for the CodeBuild repositories and their CMK flip, and `infra/test/security/customResourceKmsGrantOrdering.test.ts`
for the order of custom resources and their roles' KMS policies.

A Lambda's DynamoDB grants follow the tables its handler (and the shared modules it imports) resolves through `ResourceKeys`; `infra/test/security/complianceLambdaTableGrants.test.ts` derives those needs from the compliance handler source and asserts the synthesized role policy covers each table (read, plus the single-item write actions the module's calls use, so the compliance trigger's change stamp is held to `UpdateItem` on the asset table), so a missing grant fails the suite instead of surfacing as an `AccessDeniedException` 500 in production. The three compliance Lambdas that run evaluations (`complianceEvaluateService`, `complianceTrigger`, `complianceCascadeExecutor`) share `grantEvaluationEngineReads` in `complianceFunctions.ts`: read on the asset, asset-links, asset-file-metadata, file-attribute, asset-links-metadata, asset-file-versions, metadata-schema, workflow, pipeline, pipeline-template and asset-buckets tables, plus every asset bucket. The metadata service and the two asset-link Lambdas (`createAssetLink`, `assetLinksService`) hold `dynamodb:UpdateItem` alone on the asset table (`table.grant(fun, "dynamodb:UpdateItem")`, not `grantWriteData`) for the change stamp a metadata write or link change records on the asset row; `infra/test/security/handlerGrantScopingWave.test.ts` pins that no other write action reaches the asset table from them. The test also pins the deleted-database move's grants (D115): `grantRetirementRecordRead` gives the audit, cascade, binding and schema services `GetItem` on the evaluation table only under `dynamodb:LeadingKeys` `databaseRetirement#*` (`RETIREMENT_RECORD_READERS`), plus `BatchGetItem` on the same keys for the audit, cascade and schema services, whose cross-database listings read a page's records together (`batchRead`, `RETIREMENT_RECORD_BATCH_READERS`, D133); `databaseService` (built in `databaseFunctions.ts`) and the trigger hold the move's writes (`RETIREMENT_MOVE_WRITES`) and `sqs:SendMessage` on the compliance trigger queue with `COMPLIANCE_TRIGGER_QUEUE_URL`; the binding service sends on the same queue (D118's queued evaluations, and the first message of a database binding change applied in the background, D161) and holds `GetItem`, `PutItem` and `UpdateItem` on the evaluation table only under `dynamodb:LeadingKeys` `bindingApply#*` for that change's apply record (`grantBindingApplyRecordWrite`, `BINDING_APPLY_RECORD_WRITERS`); and the schema service reads the workflow and pipeline V2 tables with `GetItem` only (`GET_ITEM_ONLY_READS`, the pipeline-rule save check). Because `databaseService` now references the trigger queue, the queue's URL and ARN cross from the compliance builder into the API stack that builds `databaseService`; keep that in mind for `apiStackCeilings.test.ts`. The compliance trigger opts out of Lambda recursive-loop detection in the partitions that have it (`complianceTriggerRecursiveLoop`: `RecursiveLoop: Allow` in `aws` and `aws-eusc`, omitted in GovCloud; `test/storage/bucketSyncRecursiveLoop.test.ts`), because a deleted database's compliance move and a database binding change applied in the background (D161) continue themselves on its own queue for as many runs as the database's size needs, more than the detection's chain limit of about 16, which would otherwise stop the invocation and dead-letter its whole batch.

The compliance trigger consumes the asset and file indexer topics through its own SQS queue (`ComplianceTriggerQueue` + `ComplianceTriggerDLQ`, built with both topic subscriptions in the storage stack by `buildComplianceTriggerQueue` so they exist before the API stacks update, message-body filter policies on leaf paths evaluated over `test/platform/fixtures/indexerTopicMessages.json`, batch 10, `maxConcurrency` 5, `reportBatchItemFailures`), built in `complianceFunctions.ts` with the GovCloud mapping created directly without Tags; `infra/test/platform/complianceTriggerQueue.test.ts` pins its settings and grants, and `complianceTriggerQueueNoOpenSearch.test.ts` its event source and the stream relays in a deployment without OpenSearch. The metadata service and the asset-link Lambdas hold read access only on the asset table: the trigger records metadata and link changes from the indexer events.

The compliance jobs that continue themselves (a deleted database's compliance move, a database binding change applied in the background) run in `complianceJobs` from `ComplianceJobQueue` + `ComplianceJobDLQ` (`buildComplianceJobQueue`, in the storage stack beside the trigger queue; batch 1, `maxConcurrency` 2, visibility 6 x the 5-minute timeout, 3 receives, no topic subscription). Only that Lambda sets `RecursiveLoop: Allow` (`complianceJobRecursiveLoop`, `aws` and `aws-eusc` only); each job stops itself at a run limit derived from its size instead, and the trigger keeps the detection on. Senders: the binding service, the database service and the job Lambda; the trigger sends nothing and drops a job message found on its own queue; `infra/test/platform/complianceJobQueue.test.ts` pins the queues, the event source and every role's SQS grants.

`app.compliance.autoLoadDefaultSchema` (default `true`; an unset value follows `metadataSchema.autoLoadDefaultAssetSchema`) seeds the GLOBAL `default-compliance-schema` (a `warn`-level `vams-rules-v1` metadata rule against the seeded `defaultAsset` metadata schema) through `DynamoDbComplianceSchemaDefaultsConstruct`, a Lambda-backed custom resource (handler `backend/backend/handlers/compliance/complianceDefaultSchemaSeed.py`, granted `dynamodb:PutItem` on the schema table and no other DynamoDB action, plus `globalLambdaEnvironmentsAndPermissions` and `grantAuditLogWritePermissions` for its `complianceSchemaSeed` audit record and no authorization table, in the VPC under `useForAllLambdas`). Its properties are the table name and the row without a timestamp, so two synths of the same source emit the same template and the seed runs only when the resource is created or the row changes; the handler stamps `registeredAt` when it writes and puts on the condition that the key does not exist, treating an existing row as success, so an existing row is never overwritten and Delete leaves it (tests: `infra/test/storage/complianceAssetStateIndexesAndSeed.test.ts`, `backend/tests/handlers/compliance/test_complianceDefaultSchemaSeed.py`). It requires `app.metadataSchema.autoLoadDefaultAssetSchema` (`getConfig()` rejects true/false; mirrored in ConfigBuilder `validation.ts`). Claude Code counterpart: `infra/CLAUDE.md`, the `app.compliance` entry of the configuration notes.

### **Dependency Management Standards**

#### **Standard 8: Proper Stack Dependencies**

```typescript
// ✅ CORRECT - Explicit dependency management
export class CoreVAMSStack extends cdk.Stack {
    constructor(scope: Construct, id: string, props: EnvProps) {
        super(scope, id, props);

        // Create storage first
        const storageStack = new StorageResourcesBuilderNestedStack(this, "Storage", config);

        // Create dependent stacks
        const apiStack = new ApiBuilderNestedStack(this, "Api", {
            storageResources: storageStack.storageResources,
            // other props
        });

        // Explicit dependency
        apiStack.addDependency(storageStack);
    }
}
```

## 🔧 **Backend Structure and Organization**

### **Backend Directory Structure (`/backend/`)**

All Lambda backend code (except pipelines) should be organized in the `/backend/` directory following the established domain-based structure:

```
backend/
├── backend/
│   ├── handlers/                 # Lambda function handlers organized by domain
│   │   ├── assets/              # Asset management handlers
│   │   ├── auth/                # Authentication handlers
│   │   ├── databases/           # Database management handlers
│   │   ├── metadata/            # Metadata operations handlers
│   │   ├── pipelines/           # Pipeline management handlers
│   │   ├── workflows/           # Workflow execution handlers
│   │   ├── search/              # Search and indexing handlers
│   │   ├── tags/                # Tag management handlers
│   │   └── [domain]/            # New domain-specific handlers
│   ├── customResources/         # CDK custom resource implementations
│   ├── common/                  # Shared utilities and helpers
│   ├── customConfigCommon/      # Organization-specific customizations
│   ├── customLogging/           # Logging utilities
│   └── models/                  # Data models and schemas
├── lambdaLayers/                # Reusable Lambda layers
├── tests/                       # Backend unit and integration tests
└── requirements.txt             # Python dependencies
```

### **Handler Organization Standards**

#### **Domain-Based Handler Structure**

```python
# ✅ CORRECT - Domain-based handler organization
backend/backend/handlers/assets/
├── __init__.py
├── createAsset.py              # POST /assets
├── assetService.py             # GET /assets; /database/{databaseId}/assets (list, get, update, archiveAsset, deleteAsset, unarchiveAsset)
├── assetFiles.py               # File operations
├── uploadFile.py               # File upload handling
├── downloadAsset.py            # Asset download
└── assetVersions.py            # Version management

backend/backend/handlers/auth/
├── __init__.py
├── loginProfile.py             # User profile management
├── authService.py              # Authentication operations
└── tokenValidation.py          # Token validation

# ❌ INCORRECT - Don't mix domains in single files
backend/backend/handlers/
├── allOperations.py            # BAD - mixed concerns
└── utilities.py                # BAD - unclear domain
```

#### **Handler Implementation Pattern**

```python
# ✅ CORRECT - Standard handler pattern
"""
Asset creation handler for VAMS.
Handles POST /assets endpoint.
"""

import json
import logging
from typing import Dict, Any
from backend.common.validators import validate_asset_data
from backend.common.exceptions import ValidationError, AssetError

logger = logging.getLogger(__name__)

def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """
    Lambda handler for asset creation.

    Args:
        event: API Gateway event
        context: Lambda context

    Returns:
        API Gateway response
    """
    try:
        # Extract and validate request data
        body = json.loads(event.get('body', '{}'))
        asset_data = validate_asset_data(body)

        # Business logic implementation
        result = create_asset_logic(asset_data, event)

        return {
            'statusCode': 200,
            'headers': {
                'Content-Type': 'application/json',
                'Access-Control-Allow-Origin': '*'
            },
            'body': json.dumps(result)
        }

    except ValidationError as e:
        logger.error(f"Validation error: {e}")
        return {
            'statusCode': 400,
            'body': json.dumps({'error': str(e)})
        }
    except Exception as e:
        logger.error(f"Unexpected error: {e}")
        return {
            'statusCode': 500,
            'body': json.dumps({'error': 'Internal server error'})
        }

def create_asset_logic(asset_data: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """Business logic for asset creation."""
    # Implementation details
    pass
```

### **Custom Resources Organization**

Custom resources for CDK should be placed in `/backend/backend/customResources/`:

```python
# ✅ CORRECT - Custom resource implementation
"""
Custom resource for initializing VAMS configuration.
"""

import json
import boto3
from typing import Dict, Any

def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """
    Custom resource handler for CDK.

    Handles Create, Update, Delete operations for custom resources.
    """
    try:
        request_type = event['RequestType']

        if request_type == 'Create':
            return handle_create(event, context)
        elif request_type == 'Update':
            return handle_update(event, context)
        elif request_type == 'Delete':
            return handle_delete(event, context)

    except Exception as e:
        return send_response(event, context, 'FAILED', str(e))

def handle_create(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Handle resource creation."""
    # Implementation
    return send_response(event, context, 'SUCCESS')

def send_response(event: Dict[str, Any], context: Any, status: str, reason: str = '') -> Dict[str, Any]:
    """Send response to CloudFormation."""
    # Standard CloudFormation response implementation
    pass
```

## 🔧 **Pipeline Development Patterns**

**In a fork, or for an external solution.** Pipelines have no custom lane and are not add-ons. A system pipeline that only an add-on launches is built in that add-on's stack. A fork adds a pipeline without editing these core files by deploying it as its own stack and registering it through the API (`documentation/docusaurus-site/docs/pipelines/custom-pipelines.md`), or as an externally owned pipeline bridge (`app.pipelines.externalPipelineBridges`); the custom nested stack (`infra/lib/nestedStacks/custom/customResources.ts`) is not a pipeline seam. An upstream pipeline that calls a vendor's service is still a core pipeline behind its own `app.pipelines.*` switch. The `/add-pipeline` skill's fork mode and `documentation/docusaurus-site/docs/developer/customizing-vams.md` (Known Limits) say the same; the add-on definition is in `documentation/docusaurus-site/docs/developer/addons-overview.md`.

### **Asset Data Comes From the Manifest**

A pipeline's functions and containers take what they need to know about the run's assets from the step's manifest and read no VAMS DynamoDB table or VAMS SSM parameter; only a system pipeline (a run with `systemExecutionContext`) may. VAMS writes into every step's manifest when the step starts (`executeWorkflow`, `interimPipelineTracking`): `inputAssets` (`executionRecords.manifest_input_assets`), one record per distinct input asset `{"databaseId", "assetId", "assetName", "isDistributable", "quarantineBlocked"}` (`quarantineBlocked` from `quarantineGuard.quarantine_blocks_asset`, `false` while the quarantine block is off; `null` for a value VAMS could not read; no record for an asset no longer in the live table), and `assetNestedLocations`. A pipeline that hands an asset's content out of VAMS refuses unless `isDistributable` is `true` and `quarantineBlocked` is `false`, and refuses when the field or the record is missing; the Miris upload does (`test_miris_upload_manifest_inputs.py`). A pipeline that needs another fact about an asset gets a manifest field written by VAMS, never a table grant. Mirrors `backendPipelines/CLAUDE.md` "Asset Data Comes From the Manifest".

### **Where an Input Sits in Its Asset**

Take an input's place in its asset from its manifest entry, never from its S3 key: an asset on a `bucketExistingKey` folder has keys without the asset ID, a `baseAssetsPrefix` sits in front of it, and a chained step's input is an earlier step's output in the run bucket. The entry's `relativePath` gives the output subfolder (its folder with only the first `/` removed, every empty segment kept: `//x` is in the empty-named folder `/`, not at the root), `assetRootS3Key` the asset root, and `assetRootBucket` the bucket that root is in; join the root only with `assetRootBucket`, never with the entry's `bucket`. Thread the first entry's values as `inputRelativePath`, `inputAssetRootS3Key` and `inputAssetRootBucket` (vamsExecute → openPipeline → constructPipeline → container; a strict-dataclass image receives them as `inputAsset` in the second Batch command element), and search the key for the asset ID only for a launch without them. `backendPipelines/tests/test_pipeline_input_asset_location.py` calls each hop with stub events (add a new pipeline to its `MANIFEST_PATH_PIPELINES` and its own suite to `PER_PIPELINE_SUITES`); see `backendPipelines/CLAUDE.md` "`assetId` Threading".

### **Fetching Files an Input References**

A container job role usually reads every asset bucket, so a path written inside an uploaded file (a glTF URI, a USD sublayer/reference/payload or texture path, an OBJ `mtllib`, an FBX texture name) is untrusted input that could pull another asset's content into this one's output. `backendPipelines/preview/3dThumbnail/container/preview_pipeline/dependencies.py` is the worked example (allowlist validation):

-   Accept only relative paths that, normalised against the referring file's directory, stay inside the input's asset prefix: `dependencies.confinement_root` takes the manifest's `assetRootS3Key` when it is in the input's own bucket and a proper prefix of the key, then the key up to the `assetId` segment, then the key with its `relativePath` removed from the end (an asset on a `bucketExistingKey` folder, or a file an earlier step wrote, which sits in the run's output files folder at that path), else the input's own directory. An `assetRootS3Key` without a trailing `/` is a single-file asset (`common/assetLocations.py`): its object is confined to its companion folder `{key}/` and sits at its file name there (`dependencies.relative_to_root`), never to the object's parent directory, which holds keys the asset does not hold; 3D Basic's `referenced_files.confinement_root` takes the same root as its `asset_root`. Reject absolute paths, `..` escapes, any URI scheme, control characters and values over 1,024 characters. Percent-decode only formats whose references are URIs (glTF), and check the decoded value.
-   Bound the fetch: a file count, a byte total from HeadObject before each download, a free-disk check, and a recursion depth for formats whose fetched files reference more files (USD layers).
-   Mirror the input and each fetched file at its asset-relative path under one local root, confirm with `realpath` that the local path stays under it, and skip — never fail on — a rejected or missing reference. Report what was skipped: one WARNING summary listing each skipped file with its reason (quoted with `repr`), grouped by what the loss costs (geometry layers from a USD layer's composition arcs to USD layer files, never from layer or prim metadata such as an `assetInfo` `identifier` or `customLayerData`, which stay unreported; data files, value clips included; textures and other files; read only `asset`-typed attributes to classify, never geometry samples), and a completion message that says the output is incomplete (`dependencies.IncompletePreview`). When the run has a results folder, also write one small, bounded result document there (`preview-incomplete.json`: the message, the counts by kind, at most 100 entries with a `truncated` flag, asset-relative paths, and for a reference refused as outside the asset only its reason and at most a sanitized base file name, never a bucket, host or folder), so the run's Output Results show it; a prim type the loader does not draw (points, curves, patches, planes, tetrahedral meshes) is named in the log and added to the same document as `counts.skippedPrimTypes` and `skippedPrims` only when present (the final document is held to the size cap by shortening the file list; a document without them is unchanged), so the document of every other run is unchanged; a complete run writes none, and a failed write is a WARNING, never a failed run.
-   When a third-party tool opens the referenced files itself (splat-transform reads an `.lcc2` scene's chunk files by the names its description lists), check every name the description lists before the tool starts, and refuse the conversion when one would leave the work directory or a needed file is missing. Do not rely on the fetch having skipped it: the tool would still open the path. `backendPipelines/preview/3dThumbnail/container/preview_pipeline/format_handlers/splat_handler.prepare_lcc2` is the worked example.
-   To render a whole scene, use `resolve()` in the same module rather than the thumbnail's one-pass `fetch_referenced_files`: discovery downloads only the documents that name further files and sizes the rest with HeadObject, pinning each version it returned; the fetch then downloads at those versions, so a file replaced mid-run never mixes two versions into one scene. Between the phases a caller can compare the predicted bytes with its budget and re-route the run (the SYSTEM GenAI Blender branch hands an over-budget scene to its Fargate job). Every bound stops the walk instead of failing it, and the run receives a `DependencyReport` (fetched, missing, refused, cycles, the bound that stopped it, the graph) for its manifest. The SYSTEM GenAI Blender image carries a byte-identical copy as `containers/blender/scene_dependencies.py`, pinned by `system/genAiMetadata/lambda/tests/test_sysgenai_vendored_copies.py`: edit the thumbnail module, then `cp` it over the copy.
-   Ask only for the files the loader or tool reads, and report only what it uses: an `.lcc` scene's `shcoef.bin` only when splat-transform reads it (`format_handlers/lcc_meta.lcc_data_files`, the same test as its reader) and never its `environment.bin`; an FBX's texture names are fetched but never reported in the thumbnail's incomplete preview, since its FBX loader samples no textures (`dependencies.KIND_UNSAMPLED_TEXTURE`); the scene report `resolve()` returns still lists a missing one, because Blender's FBX importer loads them. Each collector entry is `(name, percent_encoded, required, kind)`: a three-element entry reads its third element as `required`. Load the fetched files through a resolver confined to the same local root (`format_handlers/mesh_handler.asset_resolver` for glTF and OBJ), not one rooted at the input's folder: otherwise a `../` reference the fetch accepted is refused by the loader, while one outside the asset must still be refused.
-   Files an operator names in the run configuration, rather than files an input references, are validated where the run starts and again in the container, and a bad path, a missing file or a selection over the limits fails the run instead of being skipped, because the task asked for those files. `simulation/isaacLabTraining` (`trainingConfig.stageAssetPaths`) is the worked example: `lambda/openPipeline.py` resolves the paths against the manifest's asset root and counts files and bytes before the Batch job is submitted; `container/utils/aws/staging.py` lists them again, checks free disk and `realpath`, and exports the staging folder to the task as `VAMS_ASSET_FILES_DIR`. Both leave out every key that a location of another asset stored inside the asset holds, from the manifest's `assetNestedLocations`, so those files neither match a path nor count toward the limits, and both refuse the run when the manifest does not list them; the container reads the list from the step's manifest (`inputManifestS3Location`), never from the job configuration. Both repeat the core `normalize_location`, `_is_preview_of`, `contains`, `candidate_locations` and `deeper_holder`; `backendPipelines/tests/test_isaaclab_stage_location_rule_matches_core.py` holds them to `backend/backend/common/assetLocations.py`. The evaluation checkpoint and the environment package follow the same rule however the run names them: checkpoint discovery passes over a nested asset's files, a `checkpointPath`, `customEnvironmentPath`, `policyS3Uri` or `customEnvironmentS3Uri` that a nested location holds is refused, and an unknown list refuses all five routes. An explicit `s3://` address must be in `bucketAsset` under `inputAssetLocationKey` and name a key below it (`run_asset_file_uri`). The relative paths, and the part of an address below the asset root, must also be a plain path to one file (no URI scheme, `?`, `#`, backslash, control character, encoded `%2e`, `%2f` or `%5c`, `.`, `..` or empty segment; `run_asset_file_path_problem`, the same in both copies), discovery passes over a file that rule refuses, and the container applies it again; `openPipeline` lists the job configuration fields it resolved in `runAssetFiles` (an evaluation always names `policyS3Uri`, and a run with a package names `customEnvironmentS3Uri`), and the container's `require_run_asset_files` checks them against the manifest before anything is downloaded. A custom environment package comes only from the saved template: `openPipeline` refuses a `customEnvironmentPath` or `customEnvironmentS3Uri` that a JSON input file's `trainingConfig` sets, and one set on a run whose step manifest has `customTemplateOverrideUsed` true or does not carry it (`require_saved_template_environment`); `executeWorkflow` writes that field for the first step and `interimPipelineTracking` for a later step, from the step's configuration record. Cosmos Transfer's control input (`controlPath`) follows the same rule for one file: `vamsExecute` accepts only a file path relative to the asset root (no URI scheme, backslash, control character, `.`, `..` or empty segment, at most 1,024 characters) and the container checks it again and joins it to the manifest's `assetRootS3Key` in `assetRootBucket` before anything is fetched. A run whose manifest entry names no asset root has no control path: the run fails, and the container does not guess a root from the input key. Cosmos 3's `COSMOS3_CONTROL_PATH` keeps its `s3://` form and is held to the same root: `vamsExecute` and the container accept only the root's bucket and a key under it (no `.`, `..`, empty segment, backslash or encoded `%2e`, `%2f`, `%5c`; exact case). Both pipelines also refuse a control key that a location of another asset stored inside the root holds, from the manifest's `assetNestedLocations` (written by `executeWorkflow` and `interimPipelineTracking` with `fileAttribution.manifest_asset_nested_locations`), and refuse every control path when the manifest does not list them (no field, no readable record, `locations` null); the container reads it from the step's manifest (`inputManifestS3Location`), never from the definition. The launch functions and containers repeat the core `normalize_location`, `_is_preview_of` and `contains`; `backendPipelines/tests/test_cosmos_control_location_rule_matches_core.py` holds them to `backend/backend/common/assetLocations.py`. A pipeline that downloads the run's whole input prefix leaves out the same files: GR00T (`genAi/nvidia/gr00t`) passes `inputAssetRootBucket`, `inputAssetRootS3Key` and `inputManifestS3Location` through `vamsExecute`, `openPipeline` and `constructPipeline`; its container reads the list from that manifest, leaves the locations out of the `aws s3 sync` (`--exclude` patterns that keep a folder location's trailing `/`, escape glob characters and, for a single-file location, also cover the keys below it and its previews), then walks the downloaded tree with the core rule and stops the run if it finds a held file (`remove_nested_files`). It refuses a `datasetPath` or `checkpointFolder` that a nested location holds, passes over a held `gr00tOutput_*` folder when it looks for the newest checkpoint, checks `checkpointFolder` as a plain folder path, and refuses the run when the manifest does not list the locations (before the model restore). `backendPipelines/tests/test_gr00t_location_rule_matches_core.py` holds its copies of the rule to the core, and `test_nested_location_sites.py` also fails for a module that syncs `inputS3AssetPath` without the nested locations.
-   Configuration values a pipeline hands to a third-party script, as command-line arguments or environment values, are held to their accepted form (input validation by allowlist) where the run starts and again in the container: a name from the tool's own list at the pinned commit, a whole number or a number parsed within bounds, `true` or `false`, or a short list of plain names that cannot start with `-`. A value without its form fails the run with a message that names the field, never the value, and the command is built from the checked values only. GR00T N1.7 (`genAi/nvidia/gr00t`) is the worked example: `containerN1.7/n1_7_config.py` and `n1_7_profile.py`, with byte-identical copies in `lambda/` (`backendPipelines/tests/test_gr00t_n1_7_profile_twins.py`). `vamsExecuteGr00tFinetunePipeline` checks the merged template and metadata values with `n1_7_config.check_values` (each value present, no defaults and no two-field rule) and `n1_7_profile` before the job is queued; the container's `normalize` applies every rule after the asset's `gr00t_config.json` is merged, and the fine-tune and evaluation commands are built from the normalized values. `evalModalityKeys` is also held to the action keys of the dataset's `meta/modality.json`.

In code comments and docs, name the security guidance a check follows in plain words (input validation, secure XML parsing, least privilege); do not cite internal control or record ids.

### **Parsing XML From Uploaded Files**

An uploaded XML file (COLLADA, 3MF, any XML sidecar) can carry a DTD that expands entities without bound or an external entity that reads local files or URLs. Parse it as `backendPipelines/preview/3dThumbnail/container/preview_pipeline/format_handlers/xml_mesh_handler.py` does (secure XML parsing): an `xml.parsers.expat` parser whose `StartDoctypeDeclHandler`, `EntityDeclHandler`, `UnparsedEntityDeclHandler` and `ExternalEntityRefHandler` raise, with `SetParamEntityParsing(XML_PARAM_ENTITY_PARSING_NEVER)`, feeding an `ElementTree.TreeBuilder`. Never call `ElementTree.parse`/`fromstring` or `lxml` on input. The C-accelerated `ElementTree.XMLParser` does not expose its expat parser, so the handlers cannot be set on it. Check a zip-based input's central directory (total uncompressed size against free disk, compression ratio per member) before decompressing it (`utils/archive.py`). A format whose elements reference one another (3MF components, COLLADA `instance_node`) also bounds its expansion; see "Sizing a Container's Work to Its Task" below. The SYSTEM GenAI media image, which has no `xml_mesh_handler`, parses the XML parts of Office files and of the generic zip probe with `defusedxml` and reads every zip member through `backendPipelines/system/genAiMetadata/containers/media/media_extractors/common.read_zip_member`, which refuses, without decompressing it, a member whose central-directory size is above `ZIP_MEMBER_READ_MAX_BYTES` (4 MiB).

### **Reading a File's Header, Not the File**

A pipeline whose facts all live in a file's header (a TIFF's directories) reads that header by ranged GETs of the S3 object at the run's version, never the whole file and never a pixel. `media_extractors/raster.py` is the worked example, over `media_extractors/s3_ranged.RangedS3Reader` (a seekable file object that serves a read from the bytes a previous GET returned and refuses a read past its byte or request bound):

-   Walk the structure with `struct` under limits before a library decodes anything: a directory count, the entries in one directory, the bytes of any single array the library loads whole (tifffile loads the strip and tile offset arrays, strings and `SubIFDs` eagerly), and a total for all of them. Compare every declared count and offset with the object's size before reading or allocating, so a tag that claims gigabytes is refused by arithmetic and not by running out of memory.
-   A header past a limit, or bytes that are not the format, end the header read without failing the run. For a TIFF neither result is georeferenced, so the handler gives the `.tif` or `.tiff` the `image` path and keeps no `sys_raster` (`handler.py`: only a result `raster.is_georeferenced` accepts keeps the `raster` class); `offsetsTruncated` stays internal to `extract_raster`.
-   Decode the first image with the library only when the walk passed, and hand the library the reader positioned at 0 (tifffile takes a file object's current position as the start of the file). A library's convenience default can invent a value (tifffile reports `nodata` 0 for a file with no `GDAL_NODATA` tag): read the tag itself.
-   A footprint comes from one shared helper (`media_extractors/geo_reproject.py`): longitude-first axis order, edges densified, an antimeridian crossing cut into a `MultiPolygon`, no footprint for an extent containing a pole, and no footprint (never an assumed WGS84) for a CRS that does not resolve.

### **Decoding Untrusted Images and Video**

Mirrors `backendPipelines/CLAUDE.md` "Decoding Untrusted Images and Video". The 3D thumbnail container also writes previews for images, TGA/TIFF and video (`backendPipelines/preview/3dThumbnail/container/preview_pipeline/media_preview.py`, handlers `format_handlers/image_handler.py` and `video_handler.py`), registered as a second pipeline and workflow, **Media Preview Thumbnail**, from `preview/3dThumbnail/vamsSchemaMedia/` behind `app.pipelines.useMediaPreviews` (a missing block is off; the container deploys for it or for `usePreview3dThumbnail`). The rules a media decoder follows:

-   **Check the header before decoding.** The pixel count comes from the file header and is checked against `resources.image_pixel_budget` (derived from the task's memory) before any raster is allocated; Pillow's own bomb check is switched off only for `Image.open` (it raises before the size can be read) and back on at the budget for the decode. A JPEG decodes at reduced size (`draft`) when only a thumbnail is wanted. A refusal names the file type and the limit.
-   **One reader per risk.** Pillow reads what it can; a TIFF it cannot read (16-bit colour, float samples) falls back to `tifffile`, whose codecs come from `imagecodecs` (a hash-locked, wheel-only dependency: the Dockerfile's pip install carries `--only-binary=imagecodecs,av,tifffile`; its bundled libraries and licences are listed in `NOTICE.md`). The fallback decodes only `image_handler.ALLOWED_TIFF_COMPRESSIONS` (LZW, Deflate, PackBits, Zstandard, LZMA, JPEG, LERC): the compression is read from the header and refused before any decoder runs, because imagecodecs carries about 90 codecs an untrusted file must not be able to select. A TIFF compression outside that set fails with a message naming it, and the `tifffile` fallback counts a float or multi-sample image in bytes (not pixels) against the memory share before decoding. Pillow's TIFF reader applies the Orientation tag itself and every other format is turned upright from EXIF in `load_raster`, so never apply it twice. An associated-alpha gray image (Pillow mode `La`) converts to RGBA only through `LA`; `to_rgb8` covers every Pillow mode and `tests/test_thumbnail_media_images.py::TestTiffColourModes` has a fixture for each.
-   **Video opens as a local file through an allowlist.** `av.open(..., format=<name from an allowlist>, options={"protocol_whitelist": "file"})`: no network, no probing for `concat`, `hls`, `image2` or devices. Frames come from seeks at evenly spaced timestamps within a time limit and a frame cap. The image installs no Debian `ffmpeg`: PyAV's wheels carry the (LGPL) FFmpeg libraries, so the licence notice and the lock cover them.
-   **The ffmpeg command line follows the same rule.** The Cosmos 3 container converts a `.mov` input to `.mp4` before the framework, which reads only `.mp4` video (`backendPipelines/genAi/nvidia/cosmos/3/container/inference.py` `mp4_vision_path`, #3197): an argument list with no shell on absolute local paths, `-nostdin`, `-protocol_whitelist file` and `-f <demuxer>` from `CONVERTIBLE_VIDEO_DEMUXERS` before `-i`, a time limit per attempt, stream copy first and an H.264 re-encode second, the output in a work folder outside the output directory (every video there is uploaded as a run artifact), and a failure message that names the input's type, not its path. Generation and reasoning inputs both go through this one function; do not add a second ffmpeg conversion of an input file. `container/tests/test_cosmos3_mov_input.py` holds the extensions the bundles, the launch Lambda and the CDK construct accept to the types the framework reads or the container converts, so a video type added to a filter fails the test until the conversion covers it.
-   **A preview is strictly under the limit.** `image_utils.MAX_FILE_SIZE_BYTES` (5 MiB) is the same limit as `PREVIEW_FILE_SIZE_LIMIT_BYTES` in `backend/backend/common/s3PathPatterns.py` and `web/src/common/constants/fileFormats.ts`; every size check is `<`, and drift tests (`tests/test_thumbnail_media_drift.py`, `backend/tests/common/test_s3PathPatterns_preview_rule.py`, `infra/test/pipelines/useMediaPreviews.test.ts`) keep the lists and the limit equal. An image the web already shows as its own preview (extension in the shared list, size strictly under the limit) gets no preview: `openPipeline.py` ends such a run with `SendTaskSuccess` before the state machine starts. `.tga`, `.tif` and `.tiff` are never in the preview lists.
-   **Fixtures are generated in the test** (`tests/media_samples.py`): Pillow, `tifffile` and PyAV write every image and video, so nothing binary is committed.
-   **One deployment, two workflows.** The Lambda environment and the Batch states always carry the media paths; `useMediaPreviews` and `usePreview3dThumbnail` only choose which workflow is registered. A run that writes no preview (an image shown as its own preview, a downscale that saves nothing, an animated image left alone, an audio-only file) completes successfully and writes `preview-not-generated.json` under the results folder (`media_preview.NO_PREVIEW_RESULT_FILENAME`), so the execution says why. The Open Pipeline Lambda writes the same document for the runs it ends, with an inline `s3:PutObject` grant limited to that one document name in the results folders of the asset buckets; a failed write is logged at ERROR and named in the task output and the run's message. Tests assert the message and the document.

### **Sizing a Container's Work to Its Task**

A Batch/Fargate container sizes its work to the limits of the task it runs in rather than to a tier name or a constant, so it stays inside whichever job size started it. `backendPipelines/preview/3dThumbnail/container/preview_pipeline/resources.py` is the worked example:

-   Memory is the smallest of three bounds, each read when it can be: the cgroup limit (`/sys/fs/cgroup/memory.max`, v1 `memory/memory.limit_in_bytes`; "max" or a near-2^63 value means unlimited), the task memory the orchestration passes, and physical memory. The cgroup alone is not enough: on AWS Fargate the container's cgroup sets no limit and physical memory is the micro-VM's, larger than the task (31 GiB read on a 16 GiB task), so every memory-derived budget comes out too large. The thumbnail state machine therefore passes each tier's memory override as `VAMS_TASK_MEMORY_MIB` beside `VAMS_COMPUTE_TIER` (`resources.task_memory_bytes`). CPUs come from the scheduler affinity capped by `cpu.max` (v1 `cpu.cfs_quota_us`/`cpu.cfs_period_us`). `os.cpu_count()` alone reports the host's CPUs inside a quota.
-   Derive work budgets (points, triangles) from both, and set `LP_NUM_THREADS` (Mesa llvmpipe) to the CPU count before the first GL context exists.
-   Bound what a library allocates for the work, not only what it returns. VTK's `vtkQuadricClustering` allocates its grid densely (88 bytes per bin, occupied or not) and counts the bins in a C `int`, so a grid sized from the triangle budget alone overflows at the shipping budgets and aborts the process with an uncaught `std::bad_alloc` that no `except MemoryError` sees. `geometry_budget.py` also bounds the grid by the task's memory (`cluster_bin_limit`) and keeps the grid arithmetic in pure functions a test checks at each tier's budget without allocating.
-   Charge a path's own copies to that path. The renderer draws a mesh coloured per face from a copy with three corners per triangle, which measured up to 475 bytes per triangle at render against the 200 `BYTES_PER_TRIANGLE` charges. Measure such a cost on every task shape the configuration allows, not only the default: it was highest on 2 vCPU. `geometry_budget.apply_budgets` therefore holds such a mesh to `resources.cell_colour_triangle_limit` (the triangles that keep the measured peak within 60% of memory). Raising the shared constant instead would cut the budget of every mesh. The same holds for a cache a loader keeps for the whole load: the USD loader decodes each texture at most `MAX_TEXTURE_SIDE` pixels on its long side and holds the decoded textures to `usd_handler.texture_cache_limit` (a share of task memory), past which a texture is not read.
-   Bound how far an instancing format expands before any budget applies. A 3MF component, a COLLADA `instance_node`, a STEP assembly component or an FBX model connected to several parents may place the same child several times per level, so a few-KB file describes 2^depth placements and a depth limit alone allows billions. Each walk counts its nodes and placed geometry against one `format_handlers/scene_limits.SceneLimit` (the triangle budget, three vertices per triangle of it, 1,000,000 nodes) and parses each object or geometry once (input validation). Where a library expands the scene itself (OCCT's STEP transfer visits every placement; Assimp builds every FBX model placement and copies instanced geometry), count the placements from the file before handing it over (`cad_handler.assembly_occurrences`, `format_handlers/fbx_scene.scene_size`) and refuse a file over the bound. A recursive native parser can also be exhausted by nesting depth alone, independent of placement count: in the same pass `fbx_scene.scene_size` refuses an FBX whose scopes (ASCII) or node records (binary) nest past a fixed depth (`MAX_FBX_NESTING_DEPTH`), since the reader descends into each level as it opens. A library call that follows input-authored links recursively has the same exposure: `UsdShadeInput.GetValueProducingAttributes` overflows the C stack on a chain of tens of thousands of connections, so `usd_handler._input_value` follows them one at a time (`GetConnectedSources`) with a visited set and at most `MAX_CONNECTION_HOPS`. When a stage still expands past the point budget, read a deterministic sample of its gprims and instances (the USD handler counts the stage first, from the real tessellated vertex counts, without tessellating it): the items holding the outermost bounds, the items cheaper than a quarter of the average (at most a quarter of the budget and 500,000 items; thinned by the same spread past that), and an evenly spread share of the rest that takes what is left of 90% of the budget, so the sample never reaches the cap, so the preview covers the whole scene instead of the first prims read; below the budget nothing is sampled. A USD stage's rig root is left out only when it is 50 times the default prim and holds a camera and a light; a prop uploaded without its shared rig folder renders correctly but is still listed as an incomplete preview naming the missing rig layer, which is harmless because the rig is never drawn.
-   Check the input size plus output headroom against `shutil.disk_usage` before downloading, and fail with a message naming both sizes; do not keep a fixed maximum-size constant.
-   Download with a `TransferConfig` (parallel ranged GETs) on a client whose `max_pool_connections` is at least its `max_concurrency` (`utils/s3_utils.py`): botocore pools 10 connections, and urllib3 discards the connection of each concurrent request beyond the pool and reconnects. Stream line-oriented inputs from S3 (`get_object` + `iter_chunks`, resuming with a `Range` header after a dropped stream) and sample as they are read (`format_handlers/point_streams.py`).
-   Log a compute-tier environment variable when the orchestration sets one, but never branch on it; log each phase's duration (`utils/timing.py`).

### **3D Basic Conversion Image: How a Model Is Read and Written**

Paths are under `backendPipelines/conversion/3dBasic/` unless they are named in full.

The 3D Basic Conversion applies these rules in `conversion/3dBasic/lambdaContainer/referenced_files.py`
(`resolve_reference` for the path rules, one collector per format, `ConfinedResolver`). It FAILS on a
glTF/GLB buffer (the geometry) and skips a material library or texture image with a warning naming it
(`Reference.required`).
A skipped name is never in the resolver's set, and every name looked up counts toward the file limit,
found or not. Real-trimesh coverage runs in a child interpreter (`tests/test_3dbasic_real_conversions.py`)
since sibling modules stub `trimesh`.

The 3dBasic Lambda-container pipeline logs through `lambdaContainer/common/logger.py`, which is **not**
in the `customLogging/logger.py` byte-identity set and redacts only `authorization`. Its handler
therefore checks `TaskToken` before it logs anything and never logs the event
(`tests/test_3dbasic_task_token_logging.py`). The 3dBasic
`.dockerignore` keeps `tests/`, the lock and project files and caches out of its `COPY . .`.

`lambdaContainer/lambda.py` is the handler
and does all Amazon S3 traffic; the parsing runs elsewhere:

-   `requirements.txt` is the export of the image's lock **with hashes**, and the Dockerfile installs it with
    `pip install --require-hashes`. The image is a uv project (`pyproject.toml`, `uv.lock`; the optional STEP
    input is the `step` group, exported to `requirements-step.txt`): re-lock and re-export it as the developer
    guide's "Add or change a dependency" section says (Managing Python Dependencies in `developer/setup.md`),
    and bump the base image digest as the Dockerfile comment says. The lock covers Linux and macOS and CPython
    3.12 to 3.14, so the hashed export installs on a developer machine too.
    `tests/test_3dbasic_image_build_inputs.py` holds the two files, the hashes and the install flag together.
-   `size_check.py` refuses an input before it is downloaded. The handler reads the size with `HeadObject` at
    the launch version and compares it with a limit derived from `AWS_LAMBDA_FUNCTION_MEMORY_SIZE` and the
    free space of `/tmp`, using a per-format expansion factor (`MEMORY_EXPANSION_FACTORS`). The factors are the
    peak resident memory of a load and export divided by the input size, measured with the installed
    trimesh and numpy; re-measure them when either moves a major version (the module docstring lists the
    method and the figures). The same limit, less the input, bounds the files that carry geometry (buffers,
    material libraries). Texture images are budgeted apart, by decoded pixels (`texture_budget_bytes`,
    `TEXTURE_MEMORY_FACTOR`; `referenced_files.decoded_image_bytes` reads the header only), because an image's
    memory follows its pixels and not its file size. A reference left out for size is collected in
    `FetchReport.skipped_for_size`, and `lambda.incomplete_message` puts it in the run's completion message
    (the handler's `body`), so a run never reports plain success with fewer textures.
-   `conversion_worker.py` loads and exports the model in a child process started by `run_worker`: scrubbed
    environment (`worker_environment`: no `AWS_*`, `HOME=/tmp`), `RLIMIT_AS` set to the function memory plus
    `ADDRESS_SPACE_OVERHEAD_BYTES` (OpenBLAS reserves about 1.5 GB of address space at start, so a limit at the
    function memory alone refuses inputs the size check allows), and a wall-clock limit from
    `context.get_remaining_time_in_millis()` less `WORKER_RESERVE_SECONDS`. The worker imports neither boto3 nor
    trimesh at module level and creates no AWS client. A format added to the handler is parsed in
    `convert_model`, never in `lambda.py`. An OBJ output gets its materials renamed `material_<n>` first
    (`rename_materials`), because trimesh 5 writes a texture file and the `newmtl` line from the material's own
    name, which a glTF leaves free text (`/`, `:`, `..` broke the export); GLB and glTF outputs keep the names.
    A non-user worker failure logs the child's traceback from `worker.stderr` and the run's error is a generic
    message (the detail stays in the log); the work folder's path is stripped from every reported message. The
    worker is a fresh interpreter per run (about 0.4 s of start and imports); do not fork it from the handler,
    which would hand it the function's credentials in memory.
    Hardening the parent keeps (each has a test in `tests/test_3dbasic_worker_hardening.py`): `lambda.py` calls
    `prctl(PR_SET_DUMPABLE, 0)` at import so the child cannot read `/proc/<ppid>/environ` or attach to it;
    `exported_files` uploads only regular files with one name (`os.lstat`, `S_ISREG`, `st_nlink == 1`) and fails
    the run on anything else; `reap_stray_processes` (Lambda only) kills every other process of the user that
    started after the function process, so nothing outlives the worker; `conversion_worker.apply_limits` fails
    the job when `RLIMIT_AS`, `RLIMIT_FSIZE` (`size_check.file_size_limit_bytes`) or `RLIMIT_CORE` cannot be
    set; the input is read with `IfMatch` (the ETag the size check read) or its pinned version, and its size is
    compared with that check; `remove_work_dir` removes the work folder or fails the run.
    Residual exposure: the child shares the user and the network namespace of the function, so it can reach
    any network the function reaches, including the Lambda runtime API (a fixed loopback address, which does
    not return credentials). Process isolation here cannot close that without extra capabilities.
-   `scene_limits.py`, `archive_guard.py` and `xml_guard.py` are vendored from the 3D thumbnail container
    (`preview/3dThumbnail/container/preview_pipeline/`), because a build context holds only its own directory.
    `tests/test_3dbasic_vendored_guards.py` compares each with its canonical file apart from the import lines; a
    fix goes into both.
-   Handler-flow tests replace `run_worker` with `tests/inprocess_worker.py`, which runs `convert_model` with a
    stubbed trimesh. The real worker is covered by `tests/test_3dbasic_worker_process.py` and the real
    conversions; the built image by the golden suite below.
-   `tests/test_3dbasic_golden_round_trip.py` converts a generated fixture of every accepted input format to every
    written output format with the built image under the Lambda runtime interface emulator, against moto for
    Amazon S3. `tests/golden/run_golden.sh` builds the image and runs it (the `conversion-3dbasic-golden` job in
    `ci.yml` does the same); `GOLDEN_DUMP_DIR` writes the outputs, so two images compare byte for byte. A format
    added to `SUPPORTED_INPUT_FORMATS` or `SUPPORTED_OUTPUT_FORMATS` needs its fixture or column there.
-   Formats beyond what trimesh reads and writes by itself are in `model_formats.py` (load and export, called by
    `convert_model`) and `usd_io.py` (OpenUSD on `usd-core`, imported only when a USD file is read or written, so the
    worker's other runs do not pay for it). Every XML document (a DAE file, the parts of a 3MF) goes through
    `xml_guard`'s hardened parser (`model_formats.check_xml_safe`, a streaming parse that builds no tree) and a 3MF
    package through `archive_guard.check_archive` before a loader reads them. A USD file's layer references are walked
    by `usd_io.confine_dependencies` before the stage opens (relative, inside the input's directory, among the fetched
    files, at most `MAX_LAYERS` layers and `MAX_DEPTH` deep); a layer that fails the walk fails the run, a texture
    that fails it is left out and logged. A scene read from USD is bounded with `SceneLimit` and fails, rather than
    truncates, when it expands past it. The OpenUSD validators (`UsdValidation`, since `ComplianceChecker` is not in
    the `usd-core` wheel) run over every written USD file in `tests/test_3dbasic_usd_and_guards.py`; a new USD
    attribute type that the validators reject is a test failure, as `varname` as `token` was.
-   Units and up axis are `units_axes.py` (pure functions, no model library): `Options.from_config` reads the four
    optional input-configuration keys (`sourceUnits`, `targetUnits`, `sourceUpAxis`, `targetUpAxis`; a missing or
    empty value is the default), `validate_request` refuses an illegal combination before the download, and `plan`
    returns the scale, rotation and what the output declares (`worker` applies it with `apply_transform` and writes
    it into the USD stage, the DAE `<unit>` and `<up_axis>`, or the 3MF `unit` attribute). glTF is metres and Y up and
    3MF is Z up whatever is asked. The values and defaults are the template enums; `tests/test_vams_schema_bundle.py`
    reads them out of `units_axes.py` and compares. The default options must not change an existing conversion.
-   The references of USD layers and packages, COLLADA documents and FBX files are read by
    `reference_collectors.py`, vendored definition by definition from the thumbnail's `dependencies.py`
    (`tests/test_3dbasic_reference_collectors.py` compares each with its canonical source; a fix goes into both).
    They run in the worker child as a `mode: scan` job: `referenced_files.fetch_referenced_files` takes a `scan`
    callable, and `lambda.py` passes one that batches every queued file of a scanned format into one child run, so
    no USD or XML parse happens in the process that holds the credentials. For those formats nothing is required:
    a reference that cannot be used is recorded in `FetchReport.skipped_entries` with its kind, and the worker
    (`usd_io.confine_dependencies`) removes every asset path of a loose layer that is not a fetched local file
    with `UsdUtils.ModifyAssetPaths` before the stage opens, which is what makes skipping safe. A `.usdz` cannot
    be edited, so an unsafe layer path in one still fails. REFERENCE_HANDLING and MISSING_REFERENCES are parsed
    by `units_axes.Options` with the unit options; `validate_request` refuses package without `.usdz`,
    convert-linked without a USD layer input and `.usdc`/`.usda` output, and either with a unit or axis
    change. `incomplete_result.py` writes `conversion-incomplete.json` (the shape and caps of
    `preview-incomplete.json`) to the manifest's `outputs.results` prefix and builds the completion message
    and the MISSING_REFERENCES fail refusal.
-   FBX is read by the Assimp command-line tool (`/opt/assimp/bin/assimp`), which the Dockerfile's
    `assimp-builder` stage compiles on the same base image digest from a shallow clone of the release tag,
    failing unless `git rev-parse HEAD` is the pinned `ASSIMP_COMMIT` (Assimp publishes no prebuilt Linux tool
    and no source archive of its own; GitHub's generated tag archives are not byte-stable, so pin a commit,
    never an archive hash; `ASSIMP_REPO` is the mirror override; the tool also needs the assbin and assxml
    exporters to link). Before it runs, `model_formats.check_fbx_scene` sizes the scene with `fbx_scene.py`
    (vendored byte for byte from the thumbnail's `format_handlers/fbx_scene.py`, drift-tested in
    `tests/test_3dbasic_vendored_guards.py`) against `SceneLimit` and `MAX_FBX_NESTING_DEPTH`.
    `model_formats._load_fbx` runs it from the worker child, so it inherits the child's limits and scrubbed
    environment, converts to GLB in a folder beside the input and loads that through the `ConfinedResolver`;
    the unit comes from the file's `UnitScaleFactor` (`fbx_meters_per_unit`), Assimp applies the up axis.
-   COLLADA and USD scenes are sized from the file before their loader expands them: see "Sizing COLLADA and USD Scenes Before They Load" below.
-   STEP is opt-in: `ENABLE_STEP_INPUT` (build argument and environment variable, from
    `app.pipelines.useConversion3dBasic.enableStepInput`) installs `requirements-step.txt` (the export of the
    lock's `step` group). `lambda.py` refuses a STEP run before any S3 call when the variable is
    not `true`. `step_limits.py` is the thumbnail CAD handler's placement count, vendored with a drift test in
    `tests/test_3dbasic_step_input.py`. cascadio writes metres and keeps Z up. `run_golden.sh` with
    `GOLDEN_STEP=1` builds and tests the STEP image and asserts the default image holds no Open CASCADE files.
-   `model_formats.prune_for_output` removes curves (kept for glTF/GLB only) and points beside triangles (for
    the triangle-only outputs) before an export: a STEP file's edges and annotations load that way.
-   The image has no SciPy, and trimesh falls back to O(vertices x faces) loops for some work without it,
    above all `Trimesh.vertex_normals`. Outputs that always write normals (USD, COLLADA) take them from
    `vertex_normals.angle_weighted_vertex_normals` (NumPy, the same weighting); do not read
    `mesh.vertex_normals` on the conversion path, and do not fill the normal cache for OBJ/PLY/glTF, whose
    exporters write normals only when cached. `tests/test_3dbasic_no_scipy.py` converts a 163,842-vertex mesh
    to every output in a child with SciPy blocked, under a time bound; this suite's CI environment is built
    from `requirements.txt` and has no SciPy either.
-   A loose USD output's companions are written beside the layer, and every reference a loose layer holds is
    written with the path the file will have once the write-back inserts the run's output path extension
    (the manifest's `outputTarget.fileBaseExecutionPathExtension`) before each file's own name
    (`usd_io.placed_reference`, used by `write_usd` and `convert_linked` as they write). Never reopen a
    written layer to fix its paths afterwards: a large layer loaded a second time under the worker's
    address-space limit crashes the run (rule 7). `normalize_output_path_extension` and
    `apply_output_path_extension` in `usd_io.py` are vendored from
    `backend/backend/common/workflows/outputPathExtension.py` (drift test in
    `tests/test_3dbasic_output_prefix.py`). `usd_io.dependency_graph` (convert-linked) follows composition
    arcs, value clips and asset-typed attributes only, never layer or prim metadata such as a component's
    `assetInfo` identifier.
-   `size_check.OUTPUT_EXPANSION_FACTORS` (by output, then input) applies instead of `MEMORY_EXPANSION_FACTORS`
    where an output needs clearly more memory per input byte (USD and COLLADA). Each entry is the pair's
    measured peak per input byte times 1.26, the margin the input factors keep. Measure in the built image (no
    SciPy), and keep the peak at the limit under about 85 percent of the function memory: a 330 MB STL admitted
    for USDA peaked at 5,307 of 5,308 MB before the table existed. The function runs at 10,240 MB
    (`CONVERSION_MEMORY_SIZE_MB` in `conversion3dBasicFunctions.ts`, not the shared `LAMBDA_MEMORY_SIZE`); the
    factors are per input byte, so they hold at any memory, but check a changed memory size with the
    worker's own limits (`RLIMIT_AS` = memory + 2 GiB) and keep `CONVERSION_EPHEMERAL_STORAGE` above every
    memory limit (the disk check divides free `/tmp` by 4.5). The refusal names the output format. A format
    added to the handler needs its input factor and the pairs that need more.
-   Tests that convert real files (`test_3dbasic_new_formats.py`, `test_3dbasic_units_axes.py`,
    `test_3dbasic_usd_and_guards.py`) need real trimesh and usd-core, so `tests/conftest.py` imports them before the
    modules that stub `trimesh` in `sys.modules` are collected.

Claude Code counterpart: `backendPipelines/CLAUDE.md`, "Files a Model Input References" ("3D Basic Conversion image: how a model is read and written"). The pipeline development rule 5 below carries the image's logging rules.

### **Sizing COLLADA and USD Scenes Before They Load (3D Basic Conversion)**

The 3D Basic Conversion sizes a COLLADA or USD scene from the file before its loader expands it (`backendPipelines/conversion/3dBasic/lambdaContainer/expansion_bounds.py`, container-only):

-   `model_formats.check_collada_scene` counts the nodes, vertices and triangles `trimesh` places for `instance_node` and nested `node` elements (one node and one mesh for each primitive element of each geometry placed), from the hardened XML parse and a memoised count over the node graph, and refuses a scene over the bound or one that places a node inside itself.
-   `usd_io.read_usd` counts the prims `Usd.Stage.Open` composes from the layers' prim specs and arcs (references, payloads, inherits, specializes, sublayers, variants; an instanceable prim counts once, its shared content once per prototype) before it opens the stage, and refuses a scene over the bound or one whose prim composes itself.
-   Both use `expansion_bounds.max_scene_nodes(memory)`: 1,000,000 on the 10,240 MB function, in proportion above that, from the same memory input as the input size limits; this is the value of `scene_limits.MAX_SCENE_NODES`. The job carries it as `max_scene_nodes`, and the conversion passes it as `SceneLimit(max_nodes=...)`.
-   `read_usd` also takes a `deadline` (a share, `model_formats.USD_READ_TIME_SHARE`, of the job's `tool_timeout_seconds`) checked for every prim of the walk. A refusal names nodes or prims, not memory.
-   `model_formats.apply_plan` transforms a scene through `_apply_scene_transform` (trimesh's `Scene.apply_transform` rebuilds its graph cache per node).

Claude Code counterpart: `backendPipelines/CLAUDE.md`, "Files a Model Input References".

### **Direct Stamped Writes** (mirrors `backendPipelines/CLAUDE.md`)

A pipeline that writes into an asset itself, rather than staging outputs for the workflow's write-back, stamps each object with `build_workflow_provenance_metadata(database_id, asset_id, change_user_id, workflow_id, workflow_execution_id)` (`backend/backend/common/workflows/workflowProvenance.py`) using the asset row's `databaseId` and `assetId` exactly, and sets `ACL: bucket-owner-full-control`. The helper returns the six keys `databaseid`, `assetid`, `vams-changesource` (`workflowExecution`), `vams-changeuserid` (`SYSTEM_USER` when none is given), `vams-changeworkflowid` and `vams-changeworkflowexecutionid`, and raises `ValueError` for an empty id. The pipeline vendors a byte-identical copy of the module (standard library only), guarded by an md5-parity test after `backendPipelines/system/genAiMetadata/lambda/tests/test_sysgenai_vendored_copies.py`.

Bucket sync never rewrites such an object: it attributes the version by the asset location that holds its key, tags it and writes one history row, whose change source and workflow columns come from the stamp (`workflowExecution`; an unstamped write reads `direct`). The stamp is also what trigger chaining reads, so `chaining_allows_trigger` refuses the writing workflow. The pipeline also lists each write in `execution.outputs.json` ("Listing Direct Writes"), so the execution's output files name it. S3 user metadata takes ASCII only: botocore refuses a stamp whose `assetid` holds non-ASCII characters (`ParamValidationError`), so a direct write for such an asset must not be attempted with the stamp as built.

### **A Pipeline That Writes a Derived File Beside Its Input (TIF to COG Conversion)**

`conversion/cogConvert/` is the worked example of a pipeline whose output is a second version of the same content, found again by name and by attribute:

-   **Name.** The output is `<input file name>.cog.tif` in the input's own folder of the same asset (`a.tif` becomes `a.tif.cog.tif`), so `a.tif` and `a.tiff` cannot collide and the source name is the output name minus the suffix. The pipeline's default template and workflow set no `defaultOutputFileBaseExecutionPathExtension`, so the file is not moved into a subfolder. `vamsSchema` excludes `*.cog.tif` in the upload trigger's `inputFileFilters` only (the pipeline's own filter stays open so a hand-started run on a user's own non-3857 `*.cog.tif` still works), and the container exits clean on a file that is already what it would write. Other workflows that opt in with `allowWorkflowTriggerChaining` DO fire on the output (a workflow never fires on its own output), so a chaining workflow that accepts `*.tif` excludes `*.cog.tif` itself.
-   **Link attributes.** The container writes `<name>.attribute.json` for the output and for the source under `outputS3AssetMetadataPath`, flat typed string keys `cog_link_cogOf`, `cog_link_cogOfVersionId`, `cog_link_cogCompression`, `cog_link_cogToolVersion`, `cog_link_sourceCrs`, `cog_link_outputCrs` on the output and `cog_link_cogFile` on the source. A failure to write them after the output is uploaded is reported through `results/execution.status.json` (`CogLinkAttributesNotWritten`), not raised, so the file is still ingested.
-   **Skip rule.** The container reads the TIFF header with `struct` only (`tiff_header.py`, the contract's one definition of "is a COG", shared in meaning with the SYSTEM metadata extractor and the web viewer through the fixtures under `container/tests/fixtures/raster/`). A file with no georeference, or a COG already in EPSG:3857, ends the run successfully with a note in the results folder (`cog-convert-skipped.json`); a COG in any other CRS is converted, because the map viewer draws only EPSG:3857.
-   **Output profile.** `convert.py` holds `OUTPUT_CRS` and `TILING_SCHEME` (`GoogleMapsCompatible`) in one block. The tiling scheme resamples the pixels into Web Mercator; keep any change to it in that block and in the skip rule.
-   **GDAL.** Conda packages come from `container/conda-explicit.txt` (every package by URL and SHA-256, no solver), Python from the hashed `requirements.txt` exported from `container/uv.lock` (`pyproject.toml` beside it); GDAL runs as an argument list on two absolute local paths, with an allow-listed environment (no credentials or task token), sidecar discovery and the PROJ network off. Disk is checked before the download (the object plus a GiB) and again once the output grid is estimated from a warped VRT (twice the uncompressed output, because a compressed input can become a far larger COG); GDAL's cache and threads come from the task's limits (`VAMS_TASK_MEMORY_MIB`, set by the job definition). A raster straddling longitude 180 is refused (`convert.check_antimeridian`), a source with nodata and no alpha goes through a mask-band VRT (`convert.prepare_source`) so GDAL does not rewrite valid pixels, and the entry point handles SIGTERM (kill GDAL, `SendTaskFailure`, exit 143). The job role reads asset buckets and writes only under `{prefix}pipelines/*/*/output/*` (the first two segments name the workflow's FIRST pipeline and job and the execution id is per run, so a per-run prefix is not possible for a Batch task role). A task failure keeps `error` a short name (`CogConvertRefused`, `CogConvertFailed`) and puts the text in `cause`: Step Functions rejects an `error` over 256 characters, which leaves the VAMS execution RUNNING (`utils/aws/sfn.py` bounds both and retries a rejected call with a minimal payload; `pipelineEnd` forwards the container's `Cause` to the external task). the runtime image is a slim Debian that receives only `/opt/cog`.

Claude Code counterpart: `backendPipelines/CLAUDE.md`, "A Pipeline That Writes a Derived File Beside Its Input (TIF to COG Conversion)".

### **3D Basic Conversion Image: The AWS Batch Tier (#1732)**

Paths are under `backendPipelines/conversion/3dBasic/` unless they are named in full. The CDK side is the "3D Basic Conversion Batch tier (#1732)" paragraph below.

One image source builds two targets
(`docker build --target lambda|batch`; no `--target` builds `lambda`, the last stage, which is the function image
unchanged). Everything up to the `base-with-code` stage is shared (glibc, Assimp binary, locked wheels, the
`ENABLE_STEP_INPUT` argument, the conversion code); the `batch` target adds `USER 10001:10001` and
`ENTRYPOINT ["python", "-u", "batch_entry.py"]`, because a Batch job definition overrides a command and not an
entrypoint. The conversion is one function, `convert(data)` in `lambda.py`, which `lambda_handler` calls after the
envelope checks and `batch_entry.py` calls through `conversion_service.load_implementation()` (`lambda` is a
keyword, so no module imports that file by name). Do not copy conversion logic into the entry points.

-   **Where the limits come from.** `size_check.memory_limit_bytes` reads `VAMS_TASK_MEMORY_MIB` on a Batch task and
    `AWS_LAMBDA_FUNCTION_MEMORY_SIZE` on Lambda; `size_check.compute_tier` names the tier. The Batch job sizes are
    `size_check.BATCH_TASK_SIZES` ((4 vCPU, 30 GiB), (8, 60), (16, 120)); the launcher's `computeTier.JOB_SIZES` and the
    CDK construct's ladder, both added with the infrastructure change, must equal it. The attempt's
    time comes from `VAMS_ATTEMPT_DEADLINE` (epoch seconds) or `VAMS_ATTEMPT_SECONDS`
    (`conversion_service.attempt_deadline_epoch`, four hours by default). The scene triangle budget
    (`size_check.triangle_budget`, passed to the worker as `job["max_triangles"]`) is the constant 30 million on Lambda
    and `(0.9 x task memory - 300 MiB) / 270 bytes` on a Batch task (measured 266 to 279 bytes per triangle, USD to GLB),
    divided by the output's factor in `size_check.SCENE_TRIANGLE_FACTOR_BY_OUTPUT` (STL 1.45), never below 30 million. The vendored `scene_limits.py` is unchanged: the callers pass the budget in.
-   **Named results instead of errors.** The state machine sends `allowEscalation: true` on the Lambda attempt of a
    deployment with the tier. Then `convert()` returns `{"escalate": true, "reason": "size" | "memory" | "time", ...}`
    (`conversion_service.escalation_result`) for an input over the function's limits, a worker ended by SIGKILL
    (`WorkerKilledForMemory`), a worker out of time (`WorkerOutOfTime`) and a referenced file over the limits; the
    result carries the input's size, the size check's limit for each Batch job size and the memory a retry must
    exceed, so the launcher's `computeTier.choose_job_size` picks a size without holding any factor. An OPTIONAL
    referenced file the function's limits leave out (a large texture) also escalates when the flag is set, so the
    Batch run can include it; the job is sized from the input plus the declared (`HeadObject`) sizes of every
    referenced file found, fetched or not (`FetchReport.declared_bytes`), so the larger run does not skip it again.
    Without the flag the run completes as an incomplete conversion, as before. A 3MF whose declared uncompressed size
    (`size_check.check_uncompressed_size`, after the download and before any parse) is over the function's limit
    escalates the same way, with `inputBytes` the declared uncompressed size and the per-uncompressed-byte limits
    of each job size (`size_check.uncompressed_limits_by_task_memory`), but only when the largest job size admits
    it; otherwise it stays the refusal. Scene-expansion refusals (the COLLADA placement pre-count, the USD arc
    count before `Stage.Open`, the USD walk's node bound and deadline, `expansion_bounds.py`) never escalate:
    they bound the scene's structure, not the memory a larger task adds. On a Batch task the node bound and the
    3MF limit follow `VAMS_TASK_MEMORY_MIB` through `size_check.memory_limit_bytes()`, the COLLADA pre-count and
    the USD walk take the task's triangle budget, and the USD walk's deadline is 75 percent of the attempt's
    worker time. Without the flag
    (a deployment without the tier, a direct invocation, the Batch task itself) the same conditions raise the errors
    they always raised, with the same text. A format limit no memory lifts (`conversion_service.check_format_limit`: a PLY over
    4 GiB, whose loader keeps a 32-bit size) is refused before any download on both tiers and never escalated.
-   **Writer and reader bounds, both tiers.** `usd_io.check_array_bounds` runs before `write_usd` creates a stage:
    a `.usda` array whose text reaches 2 GB is refused (usd-core's text writer drops, without an error, any one array
    whose text is 2^31 bytes or more; measured whole at 2,146,875,055 bytes and dropped at 2,175,000,055, so the limit
    is the text size and not an entry count: ints are counted by their digits, a vec3f at 40 bytes, a vec2f at 27), and
    a `.usdc` or `.usdz` array over 0x7E000000 bytes (the
    LZ4 block limit) is refused because the crate would write and then fail at read. convert-linked to `.usda` applies
    the same text bound to each layer it will export (`check_layer_array_text`: ints counted by digits, other types
    estimated per entry, the message says "estimated"; the first `LAYER_SAMPLES_CHECKED` time samples of each
    attribute are read; a layer that cannot be opened is refused by name), before any file is written. The worker turns a crate's
    decompression failure into a `ValueError` saying the file could not be read (`conversion_worker.translate_error`).
-   **Worker environment.** `conversion_service.is_scrubbed` lists what the child never receives (`AWS_*`, `ECS_*`,
    `VAMS_*`, including `AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` and `ECS_CONTAINER_METADATA_URI*`, which on Fargate
    address the job role's credentials); `worker_environment` applies it on top of the passthrough list.
-   **Run document.** `conversion-run.json` (`vams.conversion3dBasic.run/v1`: tier, task memory and vCPU, seconds per
    phase, and for a continued run its reason) is written under the run's results folder only when the request carries
    `allowEscalation` (a deployment with the tier) or the run is on Batch, so a deployment without the tier writes
    nothing new. It also carries `peakWorkerMemoryMiB`, the largest peak resident memory a conversion worker reported (measured; `requiredMemoryMiB` is the size check's estimate). A failed Batch run also writes it, with `failed: true` and the error line (`pipelineEnd` reads that line to tell the workflow why a job failed, dropping the exception type of user-facing errors, and summarises the job's status reason and exit code when there is none), then fails as before; a
    failed Lambda run writes none (its error is in the workflow).
-   **Launcher.** `conversion/3dBasic/lambda/` holds the callback form's Lambdas, deployed only with
    `useConversion3dBasic.batchTier.enabled`: `vamsExecuteConversion3dBasicPipeline` (what the workflow calls, in
    place of the converter), `openPipeline` (starts the state machine, registers its log and the converter's, and passes the
    pipeline execution id to the converter, which logs it beside the workflow execution id), `selectJobSize`
    and `constructPipeline` (the tier selector, and the job's `VAMS_CONVERSION_EVENT` and the container log
    source, registered under the Batch state the run is routed to),
    `pipelineEnd` (the only function that answers the workflow's task token), the selector module `computeTier`, and the
    vendored `manifestHelper` and `customLogging`. The builders are in
    `infra/lib/nestedStacks/pipelines/conversion/3dBasic/lambdaBuilder/conversion3dBasicLauncherFunctions.ts`, each with
    its own `states:SendTaskFailure` grant (`infra/test/pipelines/taskTokenFailureGrants.test.ts`). The container's
    contract with them: the converter never receives the workflow's task token, the Batch task gets only locations in
    `VAMS_CONVERSION_EVENT`, and the job role has no `states:` permission. The job definition sets no ECS init
    process: `batch_entry.py` is the task's PID 1, so the descendants reparented to it are reaped (`reap_orphans`),
    and it makes itself non-dumpable before the worker starts (`harden_process`), so a worker child of the same user
    cannot read its environment -- the task's credential endpoint -- through `/proc/1/environ`. It sets
    `AWS_REGION` / `AWS_DEFAULT_REGION` explicitly (the S3 clients read the Region at import). The job
    ladder (4/30, 8/60, 16/120) is one list in `size_check.BATCH_TASK_SIZES`, `computeTier.JOB_SIZES` and
    `CONVERSION_3D_BASIC_BATCH_TIER_JOB_SIZES` in `infra/config/config.ts`; tests compare them.
-   **Tests.** `tests/test_3dbasic_batch_tier.py` (unit), and against the built image `tests/golden/run_golden.sh`
    (Lambda) and `GOLDEN_TARGET=batch tests/golden/run_golden.sh` (the same 176 cells, one container run each, plus
    `tests/test_3dbasic_hostile_inputs_golden.py` on both).

Claude Code counterpart: `backendPipelines/CLAUDE.md`, "3D Basic Conversion image: the AWS Batch tier (#1732)".

### **Reporting Failure on a Task-Token Pipeline**

A pipeline registered with `waitForCallback: "Enabled"` receives an AWS Step Functions task token, and the
workflow's task stays `RUNNING` until something reports against it. The pipeline owns both outcomes:
`SendTaskSuccess` on completion and **`SendTaskFailure` on every failure route**. A route that returns or
raises without reporting leaves the task pending for its full `taskTimeout` — hours on the GPU pipelines.

Both halves are required, and each is inert without the other:

-   **The handler** calls `SendTaskFailure` from every failing path — each `except` block _and_ every early
    `return` that emits a 4xx. A pre-invoke rejection is the common case: the container never starts, so
    nothing else can report.
-   **The CDK lambda builder** grants `states:SendTaskFailure` on the `vamsExecute` function itself. Verify
    the function, not the file — a builder often grants it on `openPipeline`/`pipelineEnd` while the
    `vamsExecute` builder lacks it, which reads as present to a file-level grep:

    ```bash
    awk '/export function build.*VamsExecute/,/^}/' <builder>.ts | grep -c SendTaskFailure
    ```

    Without the grant the call raises `AccessDeniedException`, the handler logs it, and the task hangs
    exactly as before.

A nested `RequestResponse` invoke needs its own result check on top of those two halves. A Lambda that
raised still returns `StatusCode` 200 — the failure is reported in `FunctionError` — so a
`StatusCode`-only check reads a failed launch as success, no route reports the token, and the callback task
blocks until `taskTimeout`. Copy the guard verbatim (canonical copy:
`backendPipelines/multi/modelOps/lambda/vamsExecuteModelOps.py`):

```python
if lambda_response.get('FunctionError'):
    raise Exception(
        "Invoke Open Pipeline Lambda Failed: " + str(lambda_response.get('FunctionError')))
```

That propagation is also why, **in the nested-invoke pipelines**, `openPipeline`'s
`abort_external_workflow` deliberately does NOT wrap its own `send_task_failure` in try/except. Swallowing
it there returns a payload-level 400 under a clean invoke — a shape the caller does not inspect — so the
failed callback becomes invisible and the task hangs for its full `taskTimeout`. Letting it propagate is
what sets `FunctionError`, so the caller reports the token under the `vamsExecute` function's own role; a
duplicate `SendTaskFailure` on an already-failed token raises `TaskDoesNotExist` inside that handler's own
wrapped abort, which only logs.

That rule's scope is the `FunctionError` channel, so it holds only where a **lambda** invokes
`openPipeline`. Where `openPipeline` is a state machine **state** instead — a `tasks.LambdaInvoke`, as in
`simulation/isaacLabTraining` — no calling lambda inspects a result and Step Functions fails the state
directly on a raise, so wrapping the callback is correct there. `grep -rn "InvocationType"
<pipeline>/lambda/*.py` is the discriminator: hits mean nested invoke, so do not wrap.

Report the token before propagating so the original error still reaches Amazon CloudWatch, and make the call
conditional on a token being present — a direct invoke carries none. The abort helpers truncate `cause` to
256 characters, which suits a one-sentence pre-invoke rejection; a handler reporting a finished JOB's outcome
carries the child's own output and bounds that text itself to fit the 32768-character limit, as
`backendPipelines/multi/rapidPipelineEKS`'s CHECK_JOB path does.

A value over either `SendTaskFailure` limit (`error` 256 characters, `cause` 32768) is rejected by the
service — botocore checks only the minimum length — and the rejection lands in the callback's own `except`,
so the token goes unreported as if no callback existed. A route that forwards an error it did not compose (a
`PipelineEnd` handler passing on `$.error`) cannot know its size.
`backendPipelines/multi/rapidPipelineEKS/lambda/taskFailureBounds.py` is the pattern: every
`send_task_failure` in that pipeline's `consolidated_handler.py` and `openPipeline.py` takes its `error` and
`cause` from `bounded_task_failure`, which returns a value within its limit unchanged, keeps the head of a
longer one with a `... [truncated from N characters]` marker inside the limit, and converts a non-string
with `str()`. A durable syntax-tree guard in `tests/test_rapidpipeline_eks_task_failure_bounds.py` holds
every call to that form.

**On the SUCCESS path, report the outcome and not the job's output.** A `SendTaskSuccess` output and the
lambda's own return value both land in the execution record, which is durable and readable by anyone who can
read the execution, and on a run that worked a third-party tool's stdout has no diagnostic value there.
Fetch the log and write it to the function's own log stream — which keeps the read permission exercised and
leaves an operator a tail — but keep it out of both payloads. A size bound is not redaction: it makes the
payload fit, it does not make the content appropriate to store. Pin both halves together
(`backendPipelines/multi/rapidPipelineEKS/lambda/tests/test_pod_log_bounding.py`): absent from the success
payloads, present in the log stream, since removing the FETCH would satisfy the first alone.

### **Reporting a Post-Write-Back Failure (`results/execution.status.json`)**

Mirrors `backendPipelines/CLAUDE.md` "Reporting a Post-Write-Back Failure". A pipeline whose outputs have already landed can still fail afterwards (it writes a file's `.attribute.json`, then a model or service refuses), and that refusal must not discard the outputs. Raising at that point routes to `SendTaskFailure` and `HandleExecutionError`, and the staged outputs are never ingested. Report it through the results channel instead:

1. Write `execution.status.json` directly under `outputS3AssetResultsPath` with the body `{"status": "FAILED", "error": "<code, up to 256 characters>", "cause": "<text, up to 1,024 characters>"}`, then **return normally**: no raise, no `SendTaskFailure`, no `$.error`. `PipelineEndTask` reports `SendTaskSuccess` and the workflow reaches its process-output step.
2. Process-output ingests `files/`, `previews/`, `metadata/` and `results/` exactly as for a succeeded run, then reads the status object on **both** terminal paths (results-only and asset write-back). `status: FAILED` records the execution and its end-state pipeline row `FAILED` with `executionError = "<error>: <cause>"` (the error alone when the cause is empty, `PipelineReportedFailure` when the error is); `status: SUCCEEDED`, or no object, leaves the outcome to the write-back result. The reported error heads `executionError`, write-back failure summaries follow, and the whole summary is bounded to 16 KiB.
3. The object is recorded as an ordinary `PipelineExecutionOutputResults` row, so the report is also readable from the execution record.

-   **`execution.status.json` is a reserved results object name** (`common.s3PathPatterns.EXECUTION_STATUS_RESULTS_FILENAME`): a document of that name under the results prefix is read as a status report whatever the pipeline meant by it.
-   **An object the step cannot use is itself recorded as a failure**: empty, malformed JSON, not UTF-8, larger than `MAX_TEXT_FIELD_BYTES` (not read past that size), or valid JSON that is not an object whose `status` is exactly `SUCCEEDED` or `FAILED`. A leading UTF-8 byte order mark is accepted; a non-string `error` or `cause` is recorded as its JSON text. Both terminal paths and every malformed shape are pinned by `backend/tests/handlers/workflows/test_processOutput_execution_status_file.py`.
-   **Use it only for a failure the pipeline chooses to record after its outputs exist.** A crash (function timeout, out-of-memory, import error) keeps the existing contract: it routes through `$.error` to `PipelineEndTask` and `SendTaskFailure`, and staged outputs may be lost.
-   A refused metadata or attribute write-back is recorded the same way from the other side: the metadata service's message follows the generic write-back failure, bounded to 1,024 characters (`backend/tests/handlers/workflows/test_processOutput_metadata_write_back_message.py`).

### **Capturing a Child Process's Output for the Execution Record**

A container that runs its real work in a child process must keep a bounded copy of that child's output. The
message it raises on failure is what the workflow stores as the execution's error, and that record is what
an operator reads. `subprocess.run(check=True)` with no capture leaves the child writing to the inherited
stdout — the output reaches Amazon CloudWatch, but the container never sees it, so the exception can only
report an exit code.

Use the `_run_streaming` helper the four deployable NVIDIA inference containers carry (canonical copy:
`backendPipelines/genAi/nvidia/cosmos/3/container/inference.py`) and put its returned tail in the raised
message:

```python
returncode, output_tail = _run_streaming(cmd, env=env, cwd=REPO_DIR)
if returncode != 0:
    raise RuntimeError(f"Inference failed with exit code {returncode}. Last output:\n{output_tail}")
```

-   **Read before you wait.** `Popen(stdout=PIPE)` followed by `wait()` with no reader is what deadlocks:
    the child blocks on `write()` once the pipe buffer fills and never exits. The helper drains as the
    child writes.
-   **`capture_output=True` does NOT deadlock** — `run()` drains through `communicate()`, reading both
    pipes concurrently (measured: 1.2 MB, no stall). It is still wrong here, for a different reason: it
    yields nothing until the child exits, so a multi-hour GPU job would log nothing while running and a
    hang would be undiagnosable. Do not restate the deadlock claim; both measurements are pinned in
    `backendPipelines/genAi/nvidia/tests/test_inference_output_capture.py`.
-   **The tail is bounded** (80 lines, 2000 chars each) so a job printing a progress line per step cannot
    grow the container's memory for the whole run.

The helper is duplicated per container rather than shared: each container is its own Docker build context
whose Dockerfile `COPY`s an explicit file list, so no shared module is importable at container runtime.
Inline it into the existing entry point rather than adding a file — a new file also needs a Dockerfile
`COPY` edit, and a missed one fails at container **runtime**, not at build. A no-drift test compares the
four deployable copies structurally, so edit one and propagate in the same change. A fifth copy sits in
`backendPipelines/genAi/nvidia/cosmos/predict/containerv1/`, retained as a reference implementation with no
configuration key that deploys it; it is outside the no-drift set, so a change made across the deployable
four does not reach it. The Splat Toolbox entry point (`backendPipelines/3dRecon/splatToolbox/container/__main__.py`)
carries the helper with one addition: it also returns whether any output line reported a CUDA out-of-memory
error, which names GPU memory in the failure cause. That copy is outside the no-drift set too, so carry a
change to the helper into it by hand.

### **Listing Direct Writes (`results/execution.outputs.json`)** (mirrors `backendPipelines/CLAUDE.md`)

`outputS3AssetResultsPath` holds small text reports only, with one exception: the reserved `execution.outputs.json`, which process-output reads as JSON up to 8 MiB and still records as a results row truncated past `MAX_TEXT_FIELD_BYTES`. A JSON report that can outgrow `MAX_TEXT_FIELD_BYTES` puts its counts before its arrays, so the stored start keeps them.

A pipeline that writes files into the output asset itself (rather than staging them under `outputS3AssetFilesPath` for the write-back) lists those writes in `execution.outputs.json` directly under `outputS3AssetResultsPath`, so the execution's output files name them. Schema v1:

```json
{
    "schemaVersion": 1,
    "directWrites": [
        {
            "relativeFileKey": "/.vams-catalog/schema.json",
            "versionId": "<S3 VersionId>",
            "bytes": 120
        },
        {
            "relativeFileKey": "/catalog/parts/p-0.parquet",
            "versionId": "<S3 VersionId>",
            "unchangedCopy": true
        }
    ],
    "directWritesOmitted": 0
}
```

-   `relativeFileKey` (asset-relative, with or without the leading `/`) and `versionId` are non-empty strings; `unchangedCopy` is an optional boolean and `bytes` an optional non-negative integer; `directWritesOmitted` is an optional non-negative integer (entries the pipeline did not list). A boolean is never read as an integer, and fields outside v1 are ignored.
-   The process-output step reads the file on the asset write-back path with one ranged GET of at most 8 MiB (`EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES`). A larger, malformed or unreadable file fails the execution (`EXECUTION_OUTPUTS_MANIFEST_FAILURE`). The results-only path (`outputLocationType: none`) does not read it. Like `execution.status.json`, the file is also recorded as an ordinary results row (truncated past `MAX_TEXT_FIELD_BYTES`).
-   Each entry becomes an output-file row of type `directWrite` (`directWriteCopy` for `unchangedCopy`), listed after the staged rows. `s3Key`, `s3VersionId` and `assetFileVersionId` name the asset file itself (the entry's `versionId`); `fileSize` is set only from `bytes`.
-   An entry is not recorded, and is counted in the result log (`DIRECT_WRITES_DROPPED_NOTE`), when its path is not a file of the output asset: a URL or `s3:` path, `/` or a folder path, a `..` segment, a first segment named like the asset or run bucket, a key outside the asset's location, a path with an empty segment (`//`, logged as `emptySegment`; it is never folded onto the path without it), a key another asset's nested location holds, and any entry for an asset whose location is a single file. Drops are logged per reason with counts, never a path.
-   Direct-write rows share the 10,000-row output-file cap (`MAX_RECORDED_OUTPUT_FILE_ROWS`) with the staged rows, which come first. A run that reaches the cap, or whose manifest has `directWritesOmitted` above 0, carries `OUTPUT_ROWS_TRUNCATED_NOTE` on its result log.
-   A run that waits for large-output copies saves the result-log notes and the omitted count with its ingestion state (`resultLogNotes`, `directWritesOmitted`), and its finalize step records them.

### **Publishing an Embedding for Vector Search (`vector.embedding.ready`)**

Mirrors `backendPipelines/CLAUDE.md` "Publishing an Embedding for Vector Search".

Any pipeline may contribute a per-file-version embedding to the vector index. The pipeline never writes
the vector table: it writes one embedding document and publishes one event on the orchestration bus, and
the vector indexer in the search stack (present only when `app.vectorSearch.enabled`) owns every table
write, including the latest/archived lifecycle of the item.

-   **Document** — `{auxTempPrefix}embedding/{sha256(fileVersionKey)}.json` in the auxiliary bucket
    (`inputOutputS3AssetAuxiliaryFilesPath` is `auxBucket` + `auxTempPrefix`), body
    `{schemaVersion: 1, databaseId, assetId, filePath, versionId, contentEtag, bucketId, fileClass, fileExt, fileSize, contentType, embeddingModelId, embeddingDimensions, analysisModelId, embedding: [...], sourceText, sourceModalities, pipelineExecutionId, workflowExecutionId, generatedAt, segmentKey, segmentKind, segmentLabel, segmentStartMs, segmentEndMs, segmentCount}`.
    `fileVersionKey` is `build_vector_file_version_key(filePath, versionId)` from
    `backend/backend/common/indexing/documentIds.py`; the object name is independent of the table key
    and consumers follow `documentS3Location`.
-   **Event** — `EventBusName` the deployment's orchestration bus, `Source` the manifest's
    `systemConfig.orchestrationEventPrefix` (`resolve_inputs()["orchestrationEventPrefix"]`),
    `DetailType` `vector.embedding.ready`, `Detail` the document's fields **without** `embedding` and
    `sourceText` plus `documentS3Location` (the `s3://` URI of the document). The publishing Lambda needs
    `events:PutEvents` on the bus and write access to the auxiliary bucket; the indexer deletes the
    document once the item is written.
-   **Segments** — one file version may carry several vectors: the whole-file document (`segmentKey ""`,
    `segmentKind "none"`, `segmentLabel ""`, `segmentStartMs`/`segmentEndMs` null) plus one document and
    one event per segment, each with a distinct `segmentKey` (≤ `SEGMENT_KEY_MAX_BYTES = 32`, built with
    `build_video_segment_key(start_ms)` / `build_text_chunk_key(index)` from
    `backend/backend/common/indexing/documentIds.py`), a `segmentKind` from `SEGMENT_KINDS`
    (`videoTime`, `textChunk`; `animationTime` reserved), and the run's total in `segmentCount`. The aux
    object name of a segment document is `{auxTempPrefix}embedding/{sha256(fileVersionKey + "#" + segmentKey)}.json`.
    Give every document of one run the same `pipelineExecutionId`: the indexer, on the whole-file document,
    deletes the version's segment items whose `pipelineExecutionId` differs, and the current run's own
    segments may arrive before or after it. A `Detail` without the six fields is indexed as a whole-file
    vector with the defaults above; an over-long key or an unknown kind is logged and dropped. Reference
    producers: `containers/media/segment_handler.py` (windows) and the chunk loop of `generateEmbedding.py`.
-   **Model discipline** — `embeddingModelId` / `embeddingDimensions` must equal the deployment's
    configured `app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId` / `embeddingDimensions`; the indexer logs and drops a
    document produced with any other model. Embed through the canonical adapter
    `backend/backend/common/vectorsearch/embeddings.py`, vendored byte-identical into the pipeline the
    way `manifestHelper.py` is, rather than calling Amazon Bedrock directly.
-   **Reference producer** — `backendPipelines/system/genAiMetadata/lambda/generateEmbedding.py`; its
    bundle and tests are the worked example of the document, the event, and the failure path
    (see [Reporting Failure on a Task-Token Pipeline](#reporting-failure-on-a-task-token-pipeline)). The user-facing statement of this contract is
    `documentation/docusaurus-site/docs/pipelines/custom-pipelines.md`.
-   **Environment variables** (pipeline handlers read `os.environ` directly; none of these resolves
    through SSM). `EMBEDDING_MODEL_ID` and `EMBEDDING_DIMENSIONS` (`bedrockModels.embeddingModelId` /
    `embeddingDimensions`, the same values the search stack's `vectorIndexEnvironment()` gives the
    indexer) are set by `systemGenAiMetadataFunctions.ts` on `generateEmbedding` and `segmentAnalyze` and
    read at import by `containers/media/segment_handler.py` — the model-discipline rule above is what
    makes them mandatory on every producer. `BEDROCK_GUARDRAIL_IDENTIFIER` and `BEDROCK_GUARDRAIL_VERSION`
    (the created guardrail's `GuardrailId` and published `Version` attributes when
    `app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled`, else the operator's
    `bedrockGuardrail.{guardrailIdentifier,guardrailVersion}` pair, set both or neither — `config.ts` refuses
    one without the other and refuses the pair together with `create.enabled`, and refuses a configuration in which the pipeline calls Amazon Bedrock, with `useGenAiAnalysis` or `app.vectorSearch.enabled` on, and names no guardrail; every partition, no opt-out) are set on `generateMetadata`,
    `segmentAnalyze` and `generateEmbedding` and read through `bedrockGuardrail.py` (byte-identical copy in the
    media image): when unset, the process logs `GUARDRAIL_UNCONFIGURED_WARNING` once at cold start, every
    Converse call runs without prompt-attack filters, and the embedded text is embedded and stored as composed.
    An embeddings `InvokeModel` carries no guardrail of its own, so a producer that embeds file-derived text
    screens it first with `bedrockGuardrail.apply_guardrail_to_texts` (`ApplyGuardrail`, source `INPUT`, texts
    batched ten blocks / 20,000 characters per call) and embeds and stores the returned `GuardedText.text` — the
    masked output — never the composed text; a `blocked` verdict is not embedded and is reported skipped
    (`skipped: content filter`, a results record `analysis-skipped.json` or `embedding-skipped.json` with code
    `BedrockGuardrailIntervened`, never `execution.status.json`), the way the analysis side reports one. The builder grants
    `bedrock:ApplyGuardrail` on the guardrail ARN to every function that names it (`grantApplyGuardrail`), and
    `infra/test/pipelines/systemGenAiMetadataGuardrail.test.ts` pins the three grantees and no others; the asset
    summary's `summarizeAsset` (built beside it, `systemGenAiAssetSummaryFunctions.ts`) is granted the same
    guardrail for its one prompt and for screening a structured-output tool answer as OUTPUT.
    `BEDROCK_MAX_TOKENS` and `BEDROCK_TEMPERATURE` (`bedrockModels.inference`; temperature absent when it is
    `null`, and absent or blank means the request carries none) are set on `generateMetadata` and
    `segmentAnalyze` and read through `analysisCommon.max_tokens_from_env` / `temperature_from_env`;
    `segment_handler.py` cannot import `analysisCommon`, so it restates the two readers and its suite pins them
    equal. `BEDROCK_TEXT_MODEL_ID` (requests without an image) is on `generateMetadata` and `summarizeAsset`
    (the asset summary's one text request; empty means the analysis model): every window request carries
    frames, so `segmentAnalyze` never reads it. `ANALYSIS_MODEL_SUPPORTS_IMAGES` is on `constructPipeline` and `generateMetadata`;
    false makes `constructPipeline` set the state's `renderImages` false and `analysisModelSupportsImages`
    false, and the media branch then writes no video window plan (`VideoSegmentChoice` routes past the Map)
    and records `sys_media.videoSegments` with the reason instead.
    `VIDEO_SEGMENT_SECONDS` and `CONTENT_CHUNKING` are **not**
    environment variables: they are `{{tag}}` keys of the default template
    (`vamsSchema/templates/system-genai-metadata-default.json`) that `constructPipeline.py` resolves into
    the state's `videoSegmentSeconds` (0 = whole-file analysis only) / `contentChunking` (default `true`),
    which the media container reads from its payload with the same defaults.

### **Contract Differences Between Releases** (mirrors `backendPipelines/CLAUDE.md`)

The differences a pipeline, a fork or a script written for an earlier release can see (the input payload,
`jobName`, retries, step validation, validation messages, execution statuses and fields, the Step Functions
input) live in the porting guides, `documentation/docusaurus-site/docs/pipelines/migrating-pipelines-v25-to-v26.md`
and `migrating-pipelines-v26-to-v27.md`, with a summary in `deployment/update-the-solution.md`. A change that
alters any of them adds a line to the current porting guide and the update guide; steering describes the
current contract only.

### **Pipeline Test Conventions**

**A rule that must hold for EVERY pipeline goes in `backendPipelines/tests/`.** Pipelines are near-copies of one another, so a loose check spreads by copying — and a per-pipeline test structurally cannot catch that. `test_open_pipeline_extension_gates.py` is the worked example: it loads all nine `openPipeline.py` handlers by path and asserts each tests EXACT membership of its parsed `ALLOWED_INPUT_FILEEXTENSIONS` list, rather than `in` against the joined env string (which is substring containment — `.us` passes for `.usd,.usda`). When the test was written it covered seven pipelines: two had been fixed and five had not, with every per-pipeline suite green. The handler count is the `PIPELINES` tuple in that file (`grep -c '^    ("[A-Za-z0-9]*", "backendPipelines/' backendPipelines/tests/test_open_pipeline_extension_gates.py`).

**Give every test module a suite-private basename.** `test_extension_gate.py`, `test_manifest_refactor.py`, `test_construct_pipeline_failure_reporting.py`, `test_open_pipeline_function_error.py`, `test_pipeline_end_token_routes.py`, `test_output_relative_subdir.py`, and both `pcPotreeViewer` `conftest.py` files each exist in two or more pipelines. No tests directory carries an `__init__.py`, so one pytest process collecting two same-named modules errors with `import file mismatch` — `pytest backendPipelines/` therefore cannot run as a single command, and under a different invocation order a suite can import another pipeline's same-named module and assert against the wrong file while passing. Prefix a new file with its pipeline (`test_splat_extension_gate.py`).

**CI runs every tests directory, one process each.** The `pipelines-test` jobs in `.github/workflows/ci.yml` run `backendPipelines/ci/pipeline_tests.py`, which finds every directory named `tests` holding a `test_*.py` module and runs `python -m pytest tests -q` from its parent on Python 3.12, in a virtual environment built with uv (on `PATH`; CI installs the pinned version, and each suite's environment names it in `VAMS_PIPELINE_TESTS_UV`) from `ci/requirements-common.txt` (the export of `ci/uv.lock`: pytest plus the common base layer packages), then the nearest `requirements.txt` (the export of the directory's `uv.lock` where it has one, so the suite runs on the locked versions for the runner's Python 3.12; the coordinate transform lock forks by Python version, so its suites do not run on the 3.11 image's versions) above the tests directory (stopping below the use-case directory), then the directory's `extraRequirements` in `backendPipelines/ci/suite-settings.json` when present (test-only packages, or a pipeline Lambda layer via a repo-relative `-r backendPipelines/<use case>/<pipeline>/lambdaLayer/requirements.txt`, each with its reason). CI-only per-directory settings never go inside a pipeline folder: CDK packages those folders as Lambda code and container build contexts, so such a file changes the deployed asset. The directories are split into three groups, one job each; `pipeline_tests.py list` prints them and `run --group N --work-dir <dir>` runs one group as CI does (CI adds `--low-disk`: no pip cache, and each environment is removed after its last suite). A new tests directory runs without a workflow edit. One that cannot run on a CPU-only runner goes in `backendPipelines/ci/excluded-test-dirs.json` with its reason; a test needing an optional package the default image lacks skips with `pytest.importorskip` instead. A directory whose tests render (PyVista/VTK and the like) has a `headlessDisplay` entry in `suite-settings.json` stating why; the runner runs it under `xvfb-run -a` with the thumbnail image's rendering environment (`PYVISTA_OFF_SCREEN`, `MESA_GL_VERSION_OVERRIDE`, `VTK_DEFAULT_RENDER_WINDOW_OFFSCREEN`), and the job installs the packages `pipeline_tests.py system-packages --group N` prints (Xvfb plus Mesa, only for a group holding a rendering suite). Without a display VTK segfaults on the first render. `backendPipelines/tests/test_ci_pipeline_suites.py` fails when a test module sits outside a `tests` directory, an exclusion or a suite-settings entry is stale or has no reason, a `requirements-test.txt` or `ci-headless-display.txt` sits under `backendPipelines/`, the workflow's group matrix and `GROUP_COUNT` differ, a suite whose pipeline code opens a render window declares no headless display, or the display environment drifts from the thumbnail Dockerfile.

**Container-level smoke scripts live in `backendPipelines/ci/smoke/`, not in the pipeline folder.** They need Docker and built images, so CI does not run them; they are run by hand when a converter or its base image changes, and keeping them out of the pipeline folder keeps the deployed asset unchanged. `ci/smoke/pcPotreeViewer-formats.sh` fetches public E57/LAS/LAZ/PLY samples at pinned commits and runs them through the Potree preview's PDAL and PotreeConverter images with the stages' own commands, one TSV row per file (exit codes, input and output LAS format, point count, colour and intensity ranges, the route PotreeConverter's input took, octree points, attributes and RGB range); run it on the old and new PDAL image and diff the two (#1203). Its LAS/LAZ routing mirrors constructPipeline's header rule (point formats 0-7 direct, 8-10 through PDAL, #1215; an Extra Bytes descriptor with an unterminated name or description through PDAL, #783), reading each header with the pipeline's own `lasHeader.py`; `LAS_ROUTING=extension` reproduces the routing before both.

**Route on what the file is, not what it is named.** The Potree preview's `openPipeline` reads a LAS/LAZ input's point data record format from a ranged GET of its header (`preview/pcPotreeViewer/lambda/lasHeader.py`) and `constructPipeline` sends a format the pinned PotreeConverter cannot read through the PDAL stage. For a format it reads, a second ranged GET walks the VLR block (to the point data offset, capped at 64 KiB) and an Extra Bytes descriptor whose 32-byte name or description has no NUL, which PotreeConverter reads past (#783), is routed the same way. The read is advisory: any failure leaves the field out and keeps the extension route, so an unreadable header or VLR block never fails a launch and an execution started before the field behaves as before. A `.ply` input's header is read the same way (`preview/pcPotreeViewer/lambda/plyHeader.py`, one ranged GET of its first 64 KiB): `openPipeline` refuses a header that declares fewer than two vertices before the state machine starts, because PotreeConverter exits with code 123 on a point cloud with no extent (#2230); a header that cannot be read starts the run. Faces play no part: a mesh `.ply` with two or more vertices previews as the cloud of its vertices. Vertices that are all at one position pass the header check; the Potree stage's code-123 failure names no extent as the usual cause and points to the container logs, because PotreeConverter uses that code for other fatal input errors too.

**A suite that reads configuration from the process environment must restore it.** `splatToolbox/lambda/tests/test_extension_gate.py` reads `ALLOWED_INPUT_FILEEXTENSIONS` from the process env at import, so another suite that sets it without restoring makes splat's tests fail on unrelated assertions. Pass the value explicitly on every load, or restore what you changed.

### **Pipeline Directory Structure (`/backendPipelines/`)**

All pipeline backend code (including containers) should be organized in `/backendPipelines/` by use case:

```
backendPipelines/
├── ci/                          # CI runner for the pipeline suites (pipeline_tests.py, exclusions; smoke/ = manual container smokes)
├── tests/                       # Rules that hold for every pipeline
├── conversion/                  # File conversion pipelines
│   └── 3dBasic/                # 3D basic conversion
│       ├── lambda/             # Lambda function code
│       ├── container/          # Container code (if needed)
│       └── README.md           # Pipeline documentation
├── system/genAiMetadata/       # SYSTEM - GenAI metadata (deployment-owned, isSystem): lambda/, containers/{blender,media}, vamsSchema/ (+ vamsSchema/assetSummary/, the asset summary workflow)
├── genAi/                      # Generative AI pipelines
│   ├── cadStepAgent/           # GenAI CAD STEP agent (Strands; AgentCore Runtime or Batch Fargate)
│   │   ├── lambda/
│   │   ├── container/
│   │   ├── evaluation/         # Quality harness (corpus, goldens, LLM judge)
│   │   └── vamsSchema/
│   ├── videoSopBom/            # Video SOP/BOM extraction (Amazon Transcribe + Amazon Bedrock)
│   │   ├── lambda/
│   │   ├── container/
│   │   └── vamsSchema/
│   └── nvidia/cosmos/          # NVIDIA Cosmos pipelines
│       ├── 3/                  # Cosmos 3 (omni generation and reasoning; Edge, Nano, Super)
│       │   ├── lambda/
│       │   └── container/
│       └── predict/            # Cosmos Predict 2.5 (Text2World, Video2World; deprecated v2.8.0)
│           ├── lambda/
│           └── container/
├── preview/                    # Preview generation pipelines
│   └── pcPotreeViewer/         # Point cloud preview
│       ├── lambda/
│       └── container/
├── multi/                      # Multi-service pipelines
│   ├── rapidPipeline/          # RapidPipeline integration
│   └── modelOps/               # ModelOps integration
└── [useCase]/                  # New use case pipelines
    ├── lambda/                 # Lambda handlers
    ├── container/              # Container code
    ├── vamsSchema/             # Registration bundle (see below)
    └── README.md               # Documentation
```

### **vamsSchema Registration (required for a pipeline to be usable)**

A pipeline's CDK stack only creates AWS resources. What makes it appear in VAMS -- as a pipeline, its
templates, and a runnable workflow -- is a `vamsSchema/` bundle uploaded to the artefacts bucket and
imported at deploy time through `SYSTEM_USER` cross-calls
(`backend/backend/common/workflows/vamsSchemaImport.py`):

```
backendPipelines/{useCase}/{name}/vamsSchema/
    pipeline.json                  # required
    workflow.json                  # optional -- one built-in workflow per pipeline
    templates/{templateId}.json    # optional -- one file per template
```

The registration custom resource re-fires only when the bundle changes: `schemaHash` covers
`pipeline.json`, `workflow.json`, and the **top-level** `templates/*.json` (a subdirectory is skipped,
not read). Two rules follow:

-   **Never hash an unresolved CDK token.** Override values like `fn.functionName` stringify to
    `${Token[TOKEN.n]}`, where `n` shifts when any unrelated construct is added. Hashing that text
    re-fires every registration on an unrelated deploy, and each one overwrites operator edits to the
    built-in (rename, retuned `systemConfig`, deliberate archive) from the schema files. Substitute a
    placeholder for token values -- the resolved value still reaches CloudFormation via the
    `resourceOverrides` / `idOverrides` properties, which detect a real retarget themselves. Test:
    `infra/test/pipelines/vamsSchemaRegistrationHash.test.ts`.
-   **`executionConfigOverrides` is optional and additive.** A deployment registers an existing bundle
    with a different `executionConfig` through `VamsSchemaRegistration`'s `executionConfigOverrides`
    (`waitForCallback`, `taskTimeout`, `taskHeartbeatTimeout`, `lambdaName`). It reaches the import
    lambda as one JSON property, and `vsi.apply_execution_config_overrides` applies it after the
    resource injection (`lambdaName` here wins over `resourceOverrides.lambdaName`). Absent emits no
    property and leaves `schemaHash` unchanged; set, it is mixed into the hash, so a change re-runs the
    registration. The import's update goes through `pipelineService.update_pipeline`, so a change to a
    state-machine-relevant value redeploys every referencing workflow (bundle and custom). Tests:
    `infra/test/pipelines/vamsSchemaRegistrationExecutionConfigOverrides.test.ts`,
    `backend/tests/handlers/workflows/test_importGlobalPipelineWorkflow_execution_config_overrides.py`.
-   **Bundles share the artefacts bucket with `infra/lib/artefacts/`.** The root `DeployArtefacts`
    deployment prunes (`s3 sync --delete`) over the bucket root, so it must keep excluding
    `vamsSchema/*` -- otherwise refreshing an unrelated artefact deletes every bundle while the
    registration resources still expect to read them. It excludes `addon/*` for the same reason: the
    add-on stacks upload their own trees there. Test: `infra/test/storage/artefactsBucketPrune.test.ts`.

Register it from the pipeline's nested stack with the `VamsSchemaRegistration` construct, passing the
deploy-time resolved resource values:

```typescript
new VamsSchemaRegistration(this, "MyPipelineSchema", {
    schemaPath: path.join(__dirname, "../../../../../backendPipelines/{useCase}/{name}/vamsSchema"),
    resourceOverrides: { lambdaName: myPipelineFunction.functionName },
    importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
});
```

`pipeline.json` carries **no ARNs or account ids** -- the execution target is injected per
`executionConfig.executionType` (`lambda.resourceId`, `sqs.queueUrl`, `eventBridge.busArn`,
`deadlineCloud.farmId`), so the same file works in every account and partition. Registration is
idempotent: a redeploy overwrites the definition and clears the archived flag.

**`metadataInputs`** names what the step's input metadata file carries: the four metadata types
`assetMetadata`, `fileMetadata`, `fileAttributes`, `databaseMetadata` (each `true` when omitted) and
two opt-in sections (each `false` when omitted). `assetFileMetadata: true` makes a whole-asset (`/`) or
folder selection carry one record per current file under it (`"expanded": true`, at most 500 per
selection, archived and `*.previewFile.*` files and files the workflow's `inputFileFilters.exclude` names left out) with a `fileExpansion` block on the asset
group; `metadataSchema: true` adds a top-level `metadataSchemas` list of each involved database's
aggregated schema fields (its own and `GLOBAL`) plus `restrictMetadataOutsideSchemas`, a database
whose schema the launching user may not read being absent. A step receives a section only when the
workflow and its own pipeline (or template `overrides`) both turn it on (mirrors
`backendPipelines/CLAUDE.md`).

Several `systemConfig` conditions each produce a silently unusable pipeline or workflow when wrong:

1. **`inputFileFilters.allow` must match the file types the container handles.** These globs are what
   the execute API and the file-upload trigger match against; a missing extension makes the pipeline
   unselectable for that type with no error.
   **An omitted, empty, or `*` allow list means "any file"** and defers the decision to the rest of the
   chain (workflow -> pipeline -> the chosen template's `overrides`); an omitted exclude list excludes
   nothing. A filter only ever NARROWS eligibility. A match-everything pattern in an `exclude` list
   (`*`, `**`, `*.*`, `/*`, `/**`) is REJECTED on save at every level including triggers, since exclude
   is applied last and would remove every file — leave the list empty to exclude nothing.
2. **A `requireTemplate: true` bundle either marks a default or is deliberately mutually exclusive.**
   Execute auto-selects the default; with none, every caller must name a `templateId`. A bundle with
   exactly one template has it promoted automatically. With two or more, which shape applies is a
   product decision: mark one `"isDefault": true` when one template is the ordinary choice, or mark
   **none** when the templates are mutually exclusive outputs and choosing for the caller would produce
   the wrong artifact. Four bundles are the second shape -- `conversion-3d-basic`, `rapid-pipeline`,
   `vntana-model-ops` and `3dRecon-splat-toolbox` -- so a run naming no `templateId` is correctly
   rejected, and every trigger or script launching them must supply one.
   `infra/test/pipelines/vamsSchemaTemplateDefaults.test.ts` asserts each multi-template bundle is one
   shape or the other.
3. **`inputFileArity: "none"`** means no input files, so `assetId` / `databaseId` resolve from the
   execution's output target (`outputAssetId` / `outputDatabaseId`).
4. **`assetScope` accepts two vocabularies** -- the shorthand `{"wholeAsset": true|false}` and the
   canonical four `*Allowed` keys. A malformed value can fail the import while the deploy still exits
   0, so confirm the row landed after deploying:
5. **A partial `systemConfig` is safe — registration fills every omitted field with its default.**
   The stored record replaces `systemConfig` wholesale rather than merging, so the importer completes a
   bundle's block first: the declaration wins, omissions become the documented defaults (nested maps
   filled key-by-key). Declare only what differs. This also keeps a newly-added `systemConfig` field
   from changing the meaning of bundles written before it existed.
6. **`allowWorkflowTriggerChaining` (default `false`)** lets ANOTHER workflow's output fire this
   workflow's triggers -- how a preview or metadata built-in runs on a conversion pipeline's result. A
   file whose recorded provenance names this workflow never re-triggers it whatever the value, so a
   workflow does not loop directly on output attributed to itself. **That check is narrower than a loop
   guard.** It compares a file only against the workflow recorded as writing it, never against the chain
   of runs that led to it, and there is no depth limit and no cycle detection -- two workflows that each
   enable chaining and each write a file the other accepts fire one another indefinitely. It also
   depends on what the file records: a workflow-written file whose provenance does not name its producer
   counts as another workflow's output, so a workflow with chaining enabled can fire on a file it wrote
   itself. Keeping a chain finite is an authoring responsibility -- review the `inputFileFilters` and
   output file types of every bundle in a chain. A chained file must still match the trigger's
   `inputFileFilters`.
7. **A workflow's `defaultOutputFileBaseExecutionPathExtension` supplies the output path prefix when
   an execution names none.** It is stored UNRESOLVED, so its `{{tag}}` placeholders resolve per run --
   one stored `/{{jobName}}/` gives every execution its own output folder, because the `{{jobName}}`
   tag renders a value unique to each run and step (rule 9). The prefix is inserted
   immediately before each output file's own name, so a container's own output folders are preserved.
   **A container must therefore not create its own per-job folder** -- the workflow prefix is what
   separates runs, and a container-side folder shows up as a stray level inside every asset. The
   Gaussian Splat and Isaac Lab bundles use it for exactly this.
8. **Let the TEMPLATE decide whether a step needs an input file.** When one pipeline supports several
   modes that differ in what they consume, set the pipeline's `inputFileArity` to the LOWEST value any
   of its templates needs (usually `none`) and let each template raise it via its `overrides`
   (`inputFileArity`, `assetScope`, `metadataInputs`, `inputFileFilters` — validated on save; unknown
   keys and bad arity values are rejected). A text-to-video template then needs no input file while an
   image-to-video template on the same pipeline overrides arity to `one`. This keeps one pipeline per
   MODEL rather than one per mode, and the execute form asks for a file only when the chosen template
   consumes one. The Cosmos 3 bundles are configured this way.
   **A template's `tagSchema` is how a run gets OPERATOR-SUPPLIED options** — a prompt, a seed, an
   output format, a quality preset — so each becomes a form field rather than a hardcoded value. Each
   entry declares `tagKey` (letters/digits/underscore only, so `{{tagKey}}` substitutes), `type`
   (`string` | `integer` | `number` | `boolean` | `string-list` | `enum`), `required`, `default`,
   `enumValues` (required for `enum`), and `label` / `description` for the form. Reference every
   declared tag as `{{TAG}}` in the `configBody` — a tag the body never references is silently unused,
   so the operator fills in a field that reaches no pipeline.
   **In a `json` body, quoting is type-driven and checked on save:** an `integer`/`number`/`boolean`/
   `string-list` placeholder is a bare JSON value (`"seed": {{SEED}}`) while a `string`/`enum` one sits
   inside the string it fills (`"prompt": "{{PROMPT}}"`). The reverse is rejected with a 400, since
   quoting a typed tag would hand the container `"42"` where it expects `42`. Non-`json` formats
   (`yaml`, `xml`, `openjd`, `raw`) are stored verbatim and not shape-checked. A `tagKey` may not
   collide with a reserved system tag name or begin with the reserved `metadata_` prefix.
   **Text the container renders itself — a GenAI prompt carried in a template body — places its
   inputs as `[[TOKEN]]`, never `{{TOKEN}}`:** VAMS substitutes every declared and catalog `{{tag}}`
   in the body before the pipeline sees it, so `{{…}}` stays the channel for operator values. **A
   template never names a model:** a GenAI pipeline's model is one deployment setting whose IAM grant
   is scoped to it at synth, so the pipeline refuses a body carrying a model key rather than widening
   the grant (worked example: the Video SOP/BOM workload-profile templates, checked by
   `genAi/videoSopBom/lambda/profileRules.py` before any AWS Batch job starts). A pipeline offering a
   provider that needs no IAM grant may let a template name that provider's model: the CAD STEP
   agent's `MODEL_ID` tag selects an OpenAI model, and its `constructPipeline` refuses a Bedrock model
   id other than the deployment's before the run starts.
   **A workflow's `inputFileArity` is authored, not derived** — templates are chosen per execution, so
   set it to the MAXIMUM any pipeline/template combination in that workflow can require; a lower gate
   rejects a selection a template would have accepted.
9. **A workflow ref's `jobName` is an output-path segment, not a display label.** It becomes the
   `{jobName}` folder in `{baseAssetsPrefix}pipelines/{pipelineName}/{jobName}/output/{executionId}/files/`
   — relative to the area VAMS owns in the default asset bucket, which
   `executionRecords.run_bucket_key()` joins that bucket's `baseAssetsPrefix` onto; the state machine
   carries the relative form and the prefix as separate values. It is persisted
   on the workflow record as the derived `jobNames[]`, and is what `executeWorkflow` reads to
   reconstruct those prefixes at launch. Omit it in a bundle unless the pipeline id would not identify
   the step — blank already falls back to the pipeline id, keeping each step's output distinct. It
   takes the id charset only (3-63 chars), so **`{{tag}}` placeholders are rejected**: use the
   workflow's `defaultOutputFileBaseExecutionPathExtension` (rule 7) to vary the path per run. Do not
   confuse the FIELD with the `{{jobName}}` TAG, which renders `executionRecords.run_job_name()`: the
   step's stored `jobNames[]` entry joined to that step's `pipelineExecutionId`, at most 80 characters,
   so it differs on every run and for every step of one run. The run-bucket prefix above keeps the
   stored name, which the deployed state machine bakes in.
10. **A workflow may not list the same pipeline twice.** Per-step execute params, resolved template
    configs, and filtered inputs are all keyed by `pipelineDatabaseId:pipelineId`, so a repeated
    pipeline silently overwrites the earlier step's resolved config and both steps run identically —
    with no error. When one model needs two modes in one workflow (train then evaluate, say), ship two
    pipelines sharing a container image / ECR repo / compute environment rather than one pipeline
    listed twice with different templates.
11. **A sub-state-machine execution name must be unique at millisecond concurrency.** `openPipeline.py`
    derives the name a pipeline's own state machine runs under (`PipelineJob_<stamp>_<random>`), and
    Step Functions rejects a repeat with `ExecutionAlreadyExists`. A workflow may carry several triggers
    of one type, so one upload fans out to N simultaneous runs of the SAME pipeline — a timestamp alone
    (even to the millisecond) is not enough, so keep the random suffix. The name also namespaces
    per-execution S3 objects in some pipelines (`rp_config_{jobName}.json`), where a collision has
    concurrent runs overwrite each other's config instead of merely failing to start. Keep it within the
    80-character Step Functions limit and free of `:` and `/`. In `multi/rapidPipeline` the name is also
    the Fargate task's ECS task group, which is how the state machine finds a task still running at its
    task-level timeout to stop it (it matches the group of the cluster's running tasks to the execution
    name), so keep it unique per execution and within ECS's 255-character task group limit: pinned by
    `multi/rapidPipeline/lambda/tests/test_rapidpipeline_ecs_timeout_stop_route.py`.
12. **`isSystem: true` in `pipeline.json` / `workflow.json` makes the record deployment-owned** (mirrors
    `backendPipelines/CLAUDE.md` rule 12). The value must be a JSON boolean; any other value fails the
    registration. Only the import function's marked cross-call can set it; the API then refuses every
    change except the `enabled` switches and a template's `configBody` / `tagSchema` / `webFormJson`,
    and each registration re-asserts the shipped values, so `enabled` is a pause switch. Any principal
    allowed to invoke the import function can register system records. Every shipped system bundle
    pairs the flag with a `SYSTEM - <Area>` category: `system/genAiMetadata` and its second
    registration `system/genAiMetadata/vamsSchema/assetSummary` (both `SYSTEM - GenAI`),
    `preview/3dThumbnail` and its media registration `preview/3dThumbnail/vamsSchemaMedia` (both
    `SYSTEM - Preview`) and the zipArchive bundle (`backendPipelines/utility/zipArchive/`, below;
    `SYSTEM - Utility`). An add-on's system bundle is listed in that add-on's `CLAUDE.md`. A test that walks the shipped bundles matches every `vamsSchema*` folder. List the pipeline in
    `documentation/docusaurus-site/docs/pipelines/system-pipelines.md`.

```bash
vamscli pipeline get -d GLOBAL -p {pipelineId} --json-output
vamscli pipeline template list -d GLOBAL -p {pipelineId}
```

### **System Pipelines (`isSystem` Bundles) and the Zip Archive Pipeline** (mirrors `backendPipelines/CLAUDE.md`)

A bundle whose `pipeline.json` and `workflow.json` carry `"isSystem": true` registers a deployment-owned
record the API holds read-only except for `enabled` and template content (`backend/backend/common/workflows/systemRecords.py`), and runs of its workflow are hidden from the execution lists by default. The Zip Archive one is `utility/zipArchive/` (`utility-zip-archive`, pipeline and workflow id fixed by the CDK's `idOverrides`, database `GLOBAL`, registered only when `app.pipelines.useZipDownloads.enabled`):

-   **Two modes, decided from the run manifest.** `vamsExecuteZipArchivePipeline.py` reads the manifest's server-only `systemExecutionContext` (written only for a run VAMS launched as a system run, under the zip's `System-ZipDownload` trigger). With it, the run is a **zip download**: the context names the job and its request manifest under `vams.preparedDownloads/` in the auxiliary bucket, which is the authority for what is archived; the archive goes to the job's key and the container writes the job row's status and progress (conditional on the row being non-terminal and on this run's execution id, parsed from the orchestration event prefix). Without it, the run is an **zipArchive run**: the inputs are archived into the run's outputs files prefix and the output step ingests the archive as a new file version (outputs over 1 GiB go through the large object copy engine, so there is no size cap). Its configBody keys are `format`, `compression`, `outputFileName`, `includePatterns`, `excludePatterns`, `assetVersionId`; any other key is refused in `constructPipeline.py`.
-   **The job command carries locations, not lists.** AWS Batch bounds the size of a job's command override, so `constructPipeline.py` passes the request manifest's or the run manifest's location and the container reads the selection itself. The cross-pipeline input-version guard lists this pipeline under `CONTAINER_MANIFEST_PIPELINES` and checks the container source for the per-entry version read.
-   **Refuse the whole archive.** Before writing a byte the container checks every entry name (`resolve.check_names` with `engine/zipstream.check_member_name`: a name the archive writers refuse, such as one with a `.` or `..` segment, two entries with the same name, or a file whose name is also a folder of another entry, such as `a.txt` with `a.txt/b.txt` or the empty folder `a.txt/` (`check_file_folder_names`; no file system extracts both, #2070), refuses the archive and names both paths; nothing is renamed) and head-checks every member on its pinned version (`zip_archive_pipeline/resolve.py`, `rules.py`): a delete marker, a missing version, `GLACIER` / `DEEP_ARCHIVE`, `vams-status` archived or deleted, or a blocked extension or media type refuses the archive with a user-safe reason (`ZIPDOWNLOAD:`-prefixed in the task failure cause). A zip download carries the deployment's merged blocklists in its request manifest; a zipArchive run uses the core lists in `rules.py`, which `container/tests/test_runner.py` pins to backend `CORE_UNALLOWED_*`.
-   **Preview companions (#1622).** `resolve.expand_selection` leaves `{file}.previewFile.{ext}` keys out of the members (explicit, pinned, folder and whole-asset) unless `includePreviewFiles` is true: a zipArchive run reads it from its configBody (`constructPipeline.archive_config` accepts only a JSON boolean; the shipped `zip-archive-store` template sets `false`), a zip download from its request manifest. A missing key is false and a non-boolean refuses the archive (`rules.include_preview_files`). `rules.PREVIEW_FILE_PATTERN` mirrors backend `common/s3PathPatterns.PREVIEW_FILE_PATTERN`; `tests/test_preview_companions.py` pins the mirror and the manifest key.
-   **Streaming engine, never on disk.** `zip_archive_pipeline/engine/`: `reader.py` (ordered, byte-bounded ranged GETs of pinned versions across members, retried, length-checked), `zipstream.py` (ZIP64 local headers and 8-byte data descriptors for members that can reach 4 GiB, ZIP64 central records for any overflowing size or offset, ZIP64 end records past 65,535 entries or 4 GiB of directory, UTF-8 names, directory entries for empty folders, STORE or DEFLATE), `tarstream.py` (pax tar and tar.gz in plain write mode over a forward-only sink; the `w|` stream mode is quadratic per write and is not used), `sink.py` (multipart upload, part size `max(16 MiB, ceil(estimate / 9500))` rounded to 1 MiB and capped at 5 GiB, at most four parts in flight, aborted on any error and on SIGTERM). `container/tests/test_zip64_streaming.py` streams a member over 4 GiB and 70,000 entries and validates both with Python `zipfile` and `unzip -t` (set `ARCHIVE_TEST_TMPDIR` to put the file on disk).
-   **Container environment:** `ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE_NAME`, `ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME` (zipArchive-run asset-version pins), `TASK_TOKEN`; the VAMS task token is heartbeated every `HEARTBEAT_SECONDS` (120 s). `taskTimeout` is 12 hours.

#### **Zip Download Mode: Stops, Landed Archives and Recorded Uploads**

Mirrors the rest of the "Two modes" rule in `backendPipelines/CLAUDE.md` (the zip download mode, mode 1, unless a bullet says otherwise).

-   **A landed archive wins with one outcome (`runner.Job`).** Once the upload completed no path writes FAILED: a transient error or SIGTERM after it leaves the job to the API's read-time reconcile, which finds the archive. A SIGTERM never finalizes the job: `Job.stop()` aborts the upload and records only `stopReason` (`StatusWriter.stopped`), and every later failure of that run does the same, so the reconcile decides from the run's own status (#1125 D24). A failure that cannot tell whether the upload completed HEADs the archive and counts it only when the current object is this upload's own (its version id from CompleteMultipartUpload, else the `archiveUploadToken` it recorded on the row and stamped as `x-amz-meta-vams-copyuploadtoken`; `runner.ARCHIVE_UPLOAD_TOKEN_METADATA` mirrors `backend/backend/common/s3MetadataKeys.VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY`, pinned by `tests/test_terminal_races.py`), never by presence or size. An archive that lands after another writer finalized the job without it is deleted (this upload's version only; the job role's only `s3:Delete*`, on `vams.preparedDownloads/*`).
-   **A stop outside VAMS (#1125 D26).** When no VAMS stopper recorded the stop (`Job.stop_recorded_by_vams`, i.e. `StatusWriter.must_stop` is false; always in mode 2), the SIGTERM handler answers the zipArchive state machine's own token with `STOPPED_ERROR` `ZipArchiveContainerStopped` (`runner.answer_stop`), so a Batch terminate outside VAMS ends the run instead of waiting 11 hours. `Heartbeat` beats both the VAMS workflow token and that own token every `HEARTBEAT_SECONDS` (120), and `ZipArchiveBatchJob` has `ZIP_ARCHIVE_BATCH_HEARTBEAT` (30 minutes), so a kill without a SIGTERM ends the wait within 30 minutes. Step Functions records the expiry as `States.Timeout`, the same error as the 11-hour bound; `lambda/pipelineEnd.py` looks the run's job up and reports `ZipArchiveHeartbeatLost`, `ZipArchiveJobQueued` or `ZipArchiveJobNotStarted`, or keeps `States.Timeout` at the bound, and ends a job still queued or running (`tests/test_stop_outside_vams.py`).
-   **A SIGTERM during the Complete.** While the archive's CompleteMultipartUpload is in flight (`MultipartSink.completing`) a SIGTERM neither aborts nor writes FAILED: S3 answers 204 to an abort sent then and lets the Complete land (#1123 D1), so `Job.stop()` returns False and `sigterm_handler` lets the Complete return and its own path decide (`tests/test_abort_204.py`).
-   **No part is left behind after a stop (#1125 D16).** S3 keeps a part whose UploadPart was in flight during an abort, so each part reads the job first (`MultipartSink(should_stop=...)`; mode 1 `StatusWriter.must_stop`: the row ended, belongs to another run, or carries the stopper's `stopRequestedAt`, which backend `common/zipDownloads.request_stop` writes before its abort) and uploads nothing further. A stop the job did not make itself (`StopRequested`) aborts and returns `stopped` without a status write, since the stopper decides. `MultipartSink.abort()` cancels the queued parts, aborts, waits at most `IN_FLIGHT_WAIT_SECONDS` for the parts in flight and aborts until ListParts answers NoSuchUpload (`ABORT_SWEEP_ATTEMPTS`); a part that ends after an abort aborts again itself (`tests/test_late_parts.py`, S3 double `LateS3`).
-   **Recorded uploads.** The archive's upload id is recorded on the job row right after CreateMultipartUpload and before any part (`MultipartSink(on_created=StatusWriter.record_upload)`, `ADD archiveUploadIds`, written whatever the status, this run's row only; an upload that cannot be recorded is aborted at once), so the backend's delayed sweep (`common/zipDownloads.sweep_recorded_uploads`, about 5 and 15 minutes after a stop) aborts exactly that upload (#1125 D16 round 2; `tests/test_recorded_upload.py`).
-   **One openPipeline invoke (both modes).** `vamsExecuteZipArchivePipeline.invoke_open_pipeline` sends the synchronous openPipeline invoke once (no botocore retry, 310 s read timeout above openPipeline's 300 s timeout; only a `TooManyRequestsException` is retried), because each call starts a new archive run on the same task token (the #1205 rule; `lambda/tests/test_zip_archive_lambdas.py`).

### State Machine Logging (`stateMachineLogs`)

Every state machine VAMS creates takes `logs: stateMachineLogs(logGroup)` from `lib/helper/stateMachineLogging.ts`: level ALL with `includeExecutionData: false` (mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` "State Machine Logging"). The state input carries the workflow's task token and the Batch states' payloads, which must not persist in a log group. Never write a `logs:` literal or set `includeExecutionData: true`; `infra/test/security/stateMachineLogging.test.ts` fails a machine that logs data or skips the helper. There is no switch that turns the data back on.

### Seeded Defaults Carry a Fixed Timestamp

The default role, constraint and system user seeds carry `AUTH_DEFAULTS_SEED_TIMESTAMP` (`lib/helper/seedCustomResource.ts`) and never the synth time, so the template changes only when a shipped default changes and a deploy no longer writes the defaults over an administrator's edits (mirrors `infra/CLAUDE.md` anti-pattern 17). When you change a seeded default, set the constant to the date of the change and update the pinned hash in `test/auth/authDefaultsSeedDeterministic.test.ts`. The two seeded user-role rows take their listing key (`userListKey`) from `SEED_USER_LIST_KEY_TIME` in the same file, which never changes and is not tied to the timestamp: the seed writes its row without reading the user's other rows, so a moved key would list the user twice (`test/auth/seedUserListKey.test.ts` pins it). A seed resource's logical and physical id come from its position in the seed list, so a new default never goes in the middle of the list or before the add-on items (`...addon*DefaultConstraints`): every later seed would move and re-put its default over an administrator's edit on the next deploy. Seed a new core default apart from the indexed list under ids of its own, as the admin `job` constraint does (`..._job_<n>`; a new item appended to the list would move each time an add-on is turned on or off); `test/auth/authDefaultsSeedAddonOn.test.ts` pins the bodies of the existing seeds with an add-on on.

### Deploy-Time SDK Calls (`vamsAwsCustomResource`)

Every deploy-time AWS SDK call goes through `vamsAwsCustomResource()` (`lib/helper/customResourceRole.ts`; mirrors `infra/CLAUDE.md` anti-pattern 16). It runs as the stack's one `VamsAwsCustomResourceRole` and adds its statements to that role, so with pre-created VAMS stack roles they land in the IAM policy report instead of an `AWS::IAM::Policy` written onto a pre-created role at deploy time. Never create an `AwsCustomResource` with a `policy`; `infra/test/security/precreatedRolesNoIamWrites.test.ts` fails a synth that attaches a policy to a pre-created role. Seeds that already run as their own `role` with no `policy` (auth defaults, metadata schema defaults) are unchanged. The two custom resources the CDK provisioned-OpenSearch domain creates for itself are the one known exception (#1287).

### **Registering Sub-Processes and Logs (Abort, Stage Status, Log Sources)**

A pipeline reports the resources it starts by putting one event on the orchestration bus.
`backend/backend/handlers/workflows/sfn/registerPipelineExecution.py` appends them to the
pipeline-execution row, and three readers consume the record: abort (`registeredSubExecutions`), the
execution details API (`availableLogs` on every step; `subExecutions` with per-stage status behind
`includeSubExecutions=true`, derived at read time from the sub-state-machine definition and history —
nothing about stages is stored), and the full-mode logs API (`logSources`, one source at a time by `logId`).

Event contract:

-   `Source` = `<ORCHESTRATION_EVENT_SOURCE_PREFIX>.execution.<executionId>.pipeline.<pipelineExecutionId>`
    (the manifest/payload already carries it). The handler ignores an event whose `Source` does not end in
    `.pipeline.<pipelineExecutionId>` for the id the detail names.
-   `DetailType` = `pipeline.execution.register`.
-   `Detail.pipelineExecutionId` (required); `Detail.subExecution` =
    `{resourceType, <locator keys>, stageName?, label?}`; `Detail.logs[]` =
    `{logGroupArn, logGroupName, logStreamName, logStreamPrefix, stageName?, label?, sourceType?}` with
    `sourceType` one of `stateMachine | lambda | batch | ecs | container | custom` (anything else is stored
    as `custom`).
-   Validators: `CLOUDWATCH_LOG_GROUP_ARN`, `CLOUDWATCH_LOG_GROUP_NAME`, `LOG_STREAM_NAME` (also the prefix
    — no `:` or `*`), `SFN_STATE_NAME` (`^[^\x00-\x1f\x7f]{1,80}$`), `DISPLAY_LABEL` (same class, 1–128),
    `LOG_SOURCE_TYPE`. An invalid optional field is dropped with a warning; the entry survives.
-   Dedup is by location `(logGroupArn without ":*" | logGroupName, logStreamName, logStreamPrefix)`; a
    redelivered entry that carries `stageName` / `label` / `sourceType` the stored one lacks merges them in.
    At most 50 logs and 50 sub-executions are stored per pipeline execution. Registration stays best-effort:
    wrap `put_events` so a failure logs and returns.

What every built-in emits (the `register_sub_execution` helper in each `openPipeline.py`, or
`register_batch_job` in `executeBatchJob.py`):

-   The state-machine log entry with `sourceType: "stateMachine"`, `label: "<pipeline> state machine"`; the
    `subExecution` with `label: "<pipeline> processing"`.
-   One **container** entry per Batch state, only when the env vars are present:

    ```python
    {"logGroupArn": BATCH_JOB_LOG_GROUP_ARN, "logGroupName": BATCH_JOB_LOG_GROUP_NAME,
     "logStreamPrefix": f"{<job definition name>}/default/", "stageName": "<Batch state name>",
     "sourceType": "batch", "label": "<Batch state name> container"}
    ```

    Which group that is depends on the compute family. The ten **Fargate** job definitions (coordinate
    transform, COG conversion, the 3D Basic Conversion Batch tier, Blender renderer, 3D thumbnail, PDAL,
    Potree, video SOP/BOM extraction, zip archive, and the GenAI CAD STEP agent on its `fargate` runtime)
    write through the `awslogs` driver to a VAMS-owned,
    KMS-encrypted `/aws/vendedlogs/Pipelines/<Name><hash>` group, and
    register **that** group;
    the **GPU** Batch pipelines (NVIDIA Cosmos, FoundationFlow, GR00T, Isaac Lab, Splat Toolbox) set no log configuration,
    so theirs is AWS Batch's default `/aws/batch/job`. In both families the stream is
    `<jobDefinitionName>/default/<ecs-task-id>` — the Fargate construct sets `awslogs-stream-prefix` to the
    physical (hashed) job definition name, the same string the producer's derived `*_JOB_DEFINITION_NAME`
    resolves to. Container output does not print the VAMS execution ids, so a registered prefix that the
    real stream falls under is what lets the read skip the execution-scope terms; a prefix the stream does
    not start with reads as `scoped`, and the filter drops every container line.

-   **Batch states that submit the same job definition share one stream prefix**, so register only the
    state the run is routed to. The registration handler dedups log entries by location and keeps the
    first entry's `stageName`, so registering every such state attributes the run's container lines to
    whichever state was listed first. The 3D thumbnail pipeline's standard and large tiers are the case
    in the tree (`preview/3dThumbnail/lambda/openPipeline.py`).

-   **A state machine that runs Lambda tasks registers each task's `/aws/lambda/<function>` group** with
    `sourceType: "lambda"` and `stageName` = the state that runs it (the Map state for a function inside a
    Map), and those functions put BOTH the workflow and the pipeline execution id on every line they log.
    Every run shares the group, and a registered shared group is read with both ids as required terms, so
    a line without them is not shown and an unregistered group is not read at all. `system/genAiMetadata`
    is the example: `openPipeline` takes the function names from `ANALYSIS_FUNCTION_NAMES` and derives
    each ARN from the state machine group's, and every handler calls
    `executionLogKeys.bind_execution_ids` before it logs (the 3D render image uses a root-handler filter).

CDK rules for those env values (`infra/lib/nestedStacks/pipelines/**`):

-   The registering lambda's environment spreads one of the two helpers in
    `infra/lib/helper/batchJobLogGroup.ts`: `...vendedBatchJobLogGroupEnvironment(containerLogGroup)` for a
    Fargate pipeline (the group its `BatchFargatePipelineConstruct` was given as `logGroup`; the Potree
    builder sets `PDAL_` / `POTREE_JOB_LOG_GROUP_NAME` / `_ARN` inline because its two jobs write to two
    groups), or `...batchJobLogGroupEnvironment()` for a GPU pipeline — `BATCH_JOB_LOG_GROUP_NAME =
"/aws/batch/job"` and `BATCH_JOB_LOG_GROUP_ARN = IAMArn(BATCH_JOB_LOG_GROUP_NAME).loggroup`, the colon
    `log-group:` form. The helper is the one place the default group is named: never spell the literal or
    derive the ARN in a builder, and never `formatArn(..., ArnFormat.SLASH_RESOURCE_NAME)`, which renders
    `log-group//aws/batch/job`, fails `CLOUDWATCH_LOG_GROUP_ARN`, and degrades the entry to a name-only
    read. Beside those two, the builder sets
    the job-definition env its producer reads (`BATCH_JOB_DEFINITION_NAME` for an `openPipeline.py`, `PDAL_` /
    `POTREE_JOB_DEFINITION_NAME` for the two Potree states, the pre-existing `BATCH_JOB_DEFINITION` for an
    `executeBatchJob.py`) from the `{ jobDefinitionName }` the construct passes it — a per-builder
    `OpenPipelineBatchLogProps` interface in the `openPipeline` builders.
-   `jobDefinitionName` is the job definition **name**, never its ARN: Fargate `EcsJobDefinition` →
    `.jobDefinitionName` (a token that resolves to the hashed name); GPU `CfnJobDefinition` given a
    `jobDefinitionName` prop → that same string (never `.ref`, the ARN with revision); an unnamed
    `CfnJobDefinition` → `jobDefinitionNameFromRef(jobDef.ref)` from the same helper. An ARN in
    `logStreamPrefix` contains `:`, fails `LOG_STREAM_NAME`, and leaves the container source permanently
    `unscoped`.
-   `stageName` must equal the ASL state name, which is the CDK construct id because no construct sets
    `stateName`. `infra/test/pipelines/batchLogRegistrationEnvFargate.test.ts`,
    `batchLogRegistrationEnvGpu.test.ts` and `containerLogRegistrationEnvEcs.test.ts` synthesize each
    pipeline construct (`infra/test/support/pipelineConstructHarness.ts`), parse its ASL
    (`infra/test/support/asl.ts`) and assert that every module-level `*_STATE_NAME = "…"` literal the
    producer declares (`declaredStageNames`; for cosmos, the `COSMOS_BATCH_STATE_NAME` env value) is a
    key of `States`; renaming a Batch construct without changing the producer's `stageName` fails those
    tests instead of silently breaking the stage ⇄ history join. Declare a stage name as a module-level
    string literal, never built at runtime, or the test cannot see it.
-   A `lambda` entry uses `` `/aws/lambda/${fn.functionName}` `` with `IAMArn(name).loggroup`; never read
    `fn.logGroup` on a function without an explicit log group (it synthesizes a `Custom::LogRetention`
    resource). A producer registering many functions may take only their names in one JSON env value and
    derive each ARN from its state machine group's ARN, as `system/genAiMetadata` does, which keeps the
    function inside the 4 KB Lambda environment limit.

Producer tests (`lambda/tests/test_manifest_refactor.py`, `test_batch_job_registration.py`) assert the new
keys and that the emitted `logGroupArn` passes `CLOUDWATCH_LOG_GROUP_ARN` and `logStreamPrefix` passes
`LOG_STREAM_NAME`. Run each pipeline's `tests/` in its own pytest process (module-name collision across
pipelines).

**Work a stopped execution leaves running.** Abort and a failure elsewhere in the workflow stop a
registered `stepFunctionsExecution`, and a stopped execution runs no further states, so anything its
states started outside a Step Functions `.sync` integration keeps running unless the pipeline cleans it
up itself. `multi/rapidPipelineEKS` is the example for its Kubernetes job: CONSTRUCT_PIPELINE records each
job name under `$$.Execution.Name` in the auxiliary bucket, and an EventBridge rule on the state
machine's own `ABORTED` / `TIMED_OUT` / `FAILED` status changes invokes the handler's
`EXECUTION_END_CLEANUP`, which rejects any other state machine and deletes the recorded jobs. The rule's
`targets.LambdaFunction` permission carries `SourceArn` only, so the construct adds `SourceAccount`
(`infra/test/pipelines/eksExecutionEndCleanup.test.ts`). The target's `retryAttempts` covers only
EventBridge's delivery; a handler that returns an error body has succeeded as far as Lambda is concerned,
so `lambda_handler` raises for a 5xx `EXECUTION_END_CLEANUP` result (never for its 400/403 rejections)
and the construct pins Lambda's asynchronous retries with `configureAsyncInvoke` (no destination).

### **Pipeline Configuration Management**

#### **Configuration Structure for Pipelines**

```typescript
// ✅ CORRECT - Pipeline configuration in config.ts
export interface ConfigPublic {
    app: {
        pipelines: {
            useConversion3dBasic: {
                enabled: boolean;
            };
            usePreviewPcPotreeViewer: {
                enabled: boolean;
            };
            useSystemGenAiMetadata: {
                enabled: boolean;
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
                useFargateRenderer: boolean;
                useGenAiAnalysis: boolean;
                bedrockModels: {
                    analysisModelId: string;
                    embeddingModelId: string;
                    embeddingDimensions: number;
                };
                lambdaLimits: { maxInputFileSizeMb: number; maxPointCloudPoints: number };
                bedrockGuardrail: {
                    guardrailIdentifier: string;
                    guardrailVersion: string;
                    create: {
                        enabled: boolean;
                        promptAttackInputStrength: "LOW" | "MEDIUM" | "HIGH";
                        piiFilter: "off" | "anonymize" | "block";
                    };
                };
            };
            useRapidPipeline: {
                enabled: boolean;
                ecrContainerImageURI: string;
            };
            useModelOps: {
                enabled: boolean;
                ecrContainerImageURI: string;
            };
            useNewPipeline: {
                enabled: boolean;
                customSetting: string;
                advancedOptions: {
                    timeout: number;
                    memory: number;
                };
            };
        };
    };
}

// ✅ CORRECT - Pipeline validation in getConfig()
if (config.app.pipelines.useNewPipeline.enabled) {
    if (!config.app.pipelines.useNewPipeline.customSetting) {
        throw new Error("Configuration Error: useNewPipeline requires customSetting when enabled");
    }

    if (config.app.pipelines.useNewPipeline.advancedOptions.timeout < 60) {
        throw new Error("Configuration Error: Pipeline timeout must be at least 60 seconds");
    }
}
```

### **Pipeline Builder Integration**

#### **Adding New Pipeline to Pipeline Builder**

```typescript
// ✅ CORRECT - Pipeline builder integration pattern
export class PipelineBuilderNestedStack extends NestedStack {
    public pipelineVamsLambdaFunctionNames: string[] = [];

    constructor(parent: Construct, name: string, props: PipelineBuilderNestedStackProps) {
        super(parent, name);

        // Create pipeline network (security groups, subnets)
        const pipelineNetwork = new SecurityGroupGatewayPipelineConstruct(this, "PipelineNetwork", {
            config: props.config,
            vpc: props.vpc,
            vpceSecurityGroup: props.vpceSecurityGroup,
            privateSubnets: props.privateSubnets,
            isolatedSubnets: props.isolatedSubnets,
        });

        // Non-VPC Required Pipelines
        if (props.config.app.pipelines.useConversion3dBasic.enabled) {
            const conversion3dBasicPipelineNestedStack = new Conversion3dBasicNestedStack(
                this,
                "Conversion3dBasicNestedStack",
                {
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                }
            );

            this.pipelineVamsLambdaFunctionNames.push(
                conversion3dBasicPipelineNestedStack.pipelineVamsLambdaFunctionName
            );
        }

        // VPC-Required Pipelines
        if (props.config.app.pipelines.useNewPipeline.enabled) {
            const newPipelineNestedStack = new NewPipelineNestedStack(
                this,
                "NewPipelineNestedStack",
                {
                    config: props.config,
                    storageResources: props.storageResources,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    vpc: props.vpc,
                    pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
                    pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                }
            );

            this.pipelineVamsLambdaFunctionNames.push(
                newPipelineNestedStack.pipelineVamsLambdaFunctionName
            );
        }
    }
}
```

### **Pipeline Nested Stack Pattern**

#### **Pipeline Nested Stack Template**

```typescript
// ✅ CORRECT - Pipeline nested stack implementation
export interface NewPipelineNestedStackProps {
    config: Config.Config;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
}

export class NewPipelineNestedStack extends NestedStack {
    public readonly pipelineVamsLambdaFunctionName: string;

    constructor(scope: Construct, id: string, props: NewPipelineNestedStackProps) {
        super(scope, id);

        // Validate pipeline is enabled
        if (!props.config.app.pipelines.useNewPipeline.enabled) {
            throw new Error("NewPipeline is not enabled in configuration");
        }

        // Create pipeline Lambda function
        const pipelineLambda = this.createPipelineLambda(props);

        // Create container resources if needed
        if (props.config.app.pipelines.useNewPipeline.useContainer) {
            this.createContainerResources(props);
        }

        this.pipelineVamsLambdaFunctionName = pipelineLambda.functionName;
    }

    private createPipelineLambda(props: NewPipelineNestedStackProps): lambda.Function {
        const pipelineFunction = new lambda.Function(this, "NewPipelineFunction", {
            runtime: LAMBDA_PYTHON_RUNTIME,
            handler: "lambda_function.lambda_handler",
            code: lambda.Code.fromAsset("../backendPipelines/newPipeline/lambda"),
            layers: [props.lambdaCommonBaseLayer],
            timeout: Duration.minutes(15),
            memorySize: Config.LAMBDA_MEMORY_SIZE,

            // VPC Configuration for pipeline
            vpc: props.vpc,
            vpcSubnets: { subnets: props.pipelineSubnets },
            securityGroups: props.pipelineSecurityGroups,

            environment: {
                // Pipeline-specific environment variables
                PIPELINE_CONFIG: JSON.stringify(props.config.app.pipelines.useNewPipeline),
                S3_ASSET_AUXILIARY_BUCKET:
                    props.storageResources.s3.assetAuxiliaryBucket.bucketName,
                // Add other required environment variables
            },
        });

        // Grant necessary permissions
        props.storageResources.s3.assetAuxiliaryBucket.grantReadWrite(pipelineFunction);
        grantReadWritePermissionsToAllAssetBuckets(pipelineFunction, "read"); // writes only its run area
        kmsKeyLambdaPermissionAddToResourcePolicy(
            pipelineFunction,
            props.storageResources.encryption.kmsKey
        );

        return pipelineFunction;
    }

    private createContainerResources(props: NewPipelineNestedStackProps): void {
        // Create ECS/Batch resources for container-based processing
        // Implementation depends on pipeline requirements
    }
}
```

### **Container Integration Patterns**

#### **Container-Based Pipeline Structure**

```
backendPipelines/newPipeline/
├── lambda/
│   ├── lambda_function.py      # Pipeline orchestration Lambda
│   └── requirements.txt        # Only if the Lambda ships its own packages; then also pyproject.toml + uv.lock
├── container/
│   ├── Dockerfile              # Container definition
│   ├── app.py                  # Container application
│   ├── pyproject.toml          # uv project: direct Python dependencies
│   ├── uv.lock                 # uv lock; audited by the python-dependency-audit CI job
│   ├── requirements.txt        # uv export of uv.lock; the Dockerfile pip-installs it
│   └── scripts/                # Processing scripts
└── README.md                   # Pipeline documentation
```

#### **Lambda Container Image Functions**

**3D Basic Conversion native CAD resources (issue 2852).** `conversion3dBasicBatchTier-construct.ts` creates, only when `useConversion3dBasic.nvidiaCadConverter.enabled` is on (it needs `batchTier.enabled`; `resolveConversion3dBasicNvidiaCadConverter` in `config.ts` validates the block (and, in GPU mode, that `instanceTypes` holds only g or p types with at least one that has the memory for the largest `batchTier.maxMemoryGiB` rung; an unlisted g or p type is accepted with a warning) and fails a config that still has the removed keys `enableNativeCadInput`, `enableAutoCadRevitInput` or `nativeCad`, naming the new key), job definitions for the Dockerfile's `batch-cad` target, X86_64, with the standard job's size ladder, attempt limit, job role, execution role and log group, so the IAM is no wider. Where they run depends on `nvidiaCadConverter.cpuOnlyWithLicense`. Default (`false`): `BatchGpuPipelineConstruct` (`constructs/batch-gpu-pipeline.ts`, extended with optional `instanceTypes`, `maxVCpus`, `imageTarget`, `imageBuildArgs`, `logGroup`, `useResourceRequirements` and `retryEvaluateOnExit`, all off for the other GPU pipelines) builds an EC2 compute environment of NVIDIA GPU instances (`nvidiaCadConverter.instanceTypes`, default g5 and g6 `2xlarge` to `16xlarge`, the GovCloud and EU Sovereign templates g6 `4xlarge` and up only, the same list `defaultNvidiaCadConverterInstanceTypes` gives an absent key in `aws-us-gov` and `aws-eusc`, because neither partition offers G5 instances) with `minvCpus` 0 and `maxvCpus` 128, its own queue, and a job definition that states vCPU and memory as resource requirements and asks for one GPU. This is because NVIDIA's terms license Omniverse components to run on systems with NVIDIA Platforms; the converter does not use the GPU. `true`: a `BatchFargatePipelineConstruct` job definition on Fargate, with a synth warning (`NVIDIA_CPU_ONLY_LICENCE_WARNING`) that CPU-only use may need a licence from NVIDIA that the customer procures first; VAMS does not check it. The tier exposes the chosen job definition and queue as `nativeCadBatch` (`mode` `gpu` or `cpuOnly`). `openPipeline` carries `ENABLE_NATIVE_CAD_INPUT` and `ENABLE_AUTOCAD_REVIT_INPUT` (the second from `nvidiaCadConverter.enableAutoCadRevitInput`; never a build argument, which would change the CodeBuild image tag), and the CAD job definition carries `ENABLE_AUTOCAD_REVIT_INPUT` too, so the launcher refuses a CAD file before any job starts and the container checks again. The state machine's first choice routes `$.nativeCad` to `UseNativeCadJobSize`, `ConstructCadPipelineTask`, `CadJobSizeChoice` and three Batch states (`ConversionCadBatchJob`, `...8Vcpu`, `...16Vcpu`) on the chosen job definition and queue (`nativeCadBatch`); the standard states and ids are unchanged. The CPU-only job definition shares the standard tier's queue (`existingJobQueue`: one Fargate compute environment, one 128 vCPU ceiling for both definitions); the GPU job definition has its own queue and compute environment. `openPipeline`'s extension list gains the native CAD (and, with `enableAutoCadRevitInput`, the AutoCAD and Revit) extensions from `CONVERSION_3D_BASIC_NATIVE_CAD_EXTENSIONS` and `CONVERSION_3D_BASIC_AUTOCAD_REVIT_EXTENSIONS` (held equal to the container's sets by `test_3dbasic_cad_drift.py`); `constructPipeline` gets `CAD_BATCH_JOB_DEFINITION_NAME` and `CAD_BATCH_STATE_NAMES`. With `nvidiaCadConverter.useCodeBuild`, `conversion3dBasicNativeCadCodeBuild-construct.ts` adds a CodeBuild project (inline buildspec, `docker build --target batch-cad`), a short-named ECR repository (`-kms` with the CMK), a build-trigger custom resource and a content-addressed tag; only this image uses CodeBuild. With the converter off the pipeline's resources are unchanged, but the Dockerfile is part of the build context, so the converter Lambda and the standard Batch job definition move to a new image tag (a new job definition revision) on the upgrade, with identical image content. Tests: `conversion3dBasicNativeCad.test.ts`, `conversion3dBasicNativeCadSynthMatrix.test.ts`, `test/config/conversion3dBasicNativeCad.test.ts`. Claude Code counterpart: `backendPipelines/CLAUDE.md`, "3D Basic Conversion image: the `batch-cad` target" and "3D Basic Conversion native CAD worker".

**Shared GPU compute environments take the intersection of their keys' lists.** Several model keys can share one AWS Batch compute environment and job queue: the Cosmos 3 Super variants, the Edge keys (`edge4B`, `edgeReason4B`) and the Nano keys (`nano16B`, `nanoReason16B`). Batch cannot tell which key a job came from, so the pool is `Config.intersectInstanceTypes()` of the enabled keys' `instanceTypes`, `getConfig()` (and ConfigBuilder `validation.ts`) refuse an empty intersection naming both keys, and the environment takes the largest `maxVCpus`. A new key that shares an environment follows the same rule, so adding it with an equal list leaves the existing environment unchanged on upgrade.

**GPU instance types by Region.** Neither GovCloud Region offers G5, G6e, P5e or P4de, AWS GovCloud (US-West) offers P5 and US-East does not, and G6 is the European Sovereign Cloud's only accelerated family; in the commercial partition, `eu-west-1` offers G5 and no G6 or G6e, `us-west-1` and `ap-southeast-1` offer none of G5, G6 and G6e, and `ap-northeast-3` offers G6e alone of them (#3089). A GPU list in the `govcloud` and `eusovereign` templates names only types the partition offers. A default list filled in at synthesis, VAMS's own list for a key the config does not set, is partition-aware and then takes only the types the Region offers (`offeredDefaultInstanceTypes`, one synth warning per type left out, and an error naming the key to set when none is left): the native CAD converter (`defaultNvidiaCadConverterInstanceTypes`), Isaac Lab (`defaultIsaacLabInstanceTypes`), the Gaussian splat toolbox (`splatToolboxInstanceTypes`, from `DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES`; it has no list key, so `BatchGpuPipelineConstruct`'s own default is not used), and the Cosmos Predict or Cosmos 3 Nano compute environment that no enabled model uses (`unusedCosmosInstanceTypes`, no warning, kept whole where none is offered because it takes no job). `checkGpuInstanceTypeOfferings()` in `config.ts` checks every enabled list in `GPU_INSTANCE_TYPE_LISTS` against `GPU_FAMILIES_OFFERED_BY_REGION` (the commercial Regions an account enables by default and the GovCloud Regions from a live offering read, `eusc-de-east-1` from the public page; update procedure in `docs/developer/cdk.md`, "GPU instance types by Region"). In `aws-us-gov` and `aws-eusc` a list the config sets is used as given: one with no offered type is an error (all of them in one throw), and unoffered types in a list are a warning. In the commercial partition a list with no offered type is used as given with a warning, because AWS may offer the types by now, and a list that names an offered type loses its unoffered types (`checkGpuInstanceTypeOfferings` rewrites the list, one warning per type), because one of them would make the compute environment INVALID. In `aws-us-gov` and `aws-eusc` only, offered types outside a model tier's `sizedFor` families are a warning; the commercial Regions do not get it. The NVIDIA tiers sized for G6e, G5 or P5 keep their commercial template lists where those are not offered, so the shipped lists are refused in the restricted partitions. Mirrored in ConfigBuilder `validation.ts` as `gpu-instance-types-not-offered-*`, `gpu-instance-types-partly-offered-*`, `gpu-model-tier-untested-types-*` and `gpu-splat-toolbox-not-offered`; its copy of the table is pinned by the test. A new GPU list gets a `GPU_INSTANCE_TYPE_LISTS` row in the same change, and a newly offered family a `GPU_FAMILIES_OFFERED_BY_REGION` entry. Test: `test/config/gpuPipelinePartitionOffering.test.ts`. Claude Code counterpart: `infra/lib/nestedStacks/pipelines/CLAUDE.md`, "GPU instance types by Region".

**3D Basic Conversion native CAD template and filters (issue 2852).** CAD formats are reachable only through the `convert-native-cad-to-usd` template: a template's `overrides.inputFileFilters` replaces the pipeline's list for its runs (it is not merged), so `pipeline.json` holds no CAD extension, the seven mesh templates carry no override and the CAD template carries the native CAD set plus STEP. A CAD file chosen with a mesh template is refused by the core filter at execute time; `openPipeline` also refuses a CAD input whose configuration lacks the template's `cadTemplate` marker, naming the template (`cadFormats.check_template`). `conversion3dBasic-construct.ts` lists gated templates in `CONVERSION_3D_BASIC_GATED_TEMPLATES` and passes those whose switch is off as `excludeTemplateFiles` to `VamsSchemaRegistration` (left out of the upload, the import request and the schema hash). The importer never deletes a template, so a switch turned off later leaves the registered row, which the launcher refuses naming the switch. Tests: `infra/test/pipelines/conversion3dBasicCadTemplateRegistration.test.ts`, `backendPipelines/conversion/3dBasic/lambdaContainer/tests/test_3dbasic_cad_templates.py`, `backend/tests/common/workflows/test_3dBasic_native_cad_template.py`. The AutoCAD and Revit to USD template (`cadTemplate` marker `autocad-revit`, filter `.dwg`, `.dxf`, `.rvt`, `.rfa`) is registered only with both switches. Claude Code counterpart: `backendPipelines/CLAUDE.md`, "3D Basic Conversion native CAD template and filters".

**3D Basic Conversion native CAD worker (issue 2852).** A CAD input never runs on the Lambda function: `openPipeline` refuses a CAD file the deployment does not accept (naming `nvidiaCadConverter.enabled` or `nvidiaCadConverter.enableAutoCadRevitInput`), reads the input's size, picks the smallest permitted job size and starts the state machine with `nativeCad: true`, which routes it to the CAD Batch states. The worker (`lambdaContainer/native_cad.py`, started by `native_cad_entry.py` through `batch_entry.main`, never from `lambda.convert()`) stages the files beside the input (its own folder and below, never another asset's files from the manifest's `assetNestedLocations`, nothing when they are unknown), runs `usd-convert-cad` as a subprocess (fixed argument list, no shell, time, address-space and file-size limits, scrubbed environment, redacted capped output) and succeeds only on exit 0, a non-empty output and at least one mesh or curve. The extension sets, memory factors (50 native, 50 AutoCAD, 75 Revit, assumed: measured only on files up to 1.3 MB), refusal text and job-size ladder are repeated in `cad_formats.py`, `lambda/cadFormats.py` and the CDK strings and held equal by `test_3dbasic_cad_drift.py`; a Revit file of 2 GiB or more is refused. The `batch-cad` stage is Debian (the wheel needs glibc 2.35, the Amazon Linux stages have 2.34) and installs boto3 by hash from `native_cad_deps/` (its own uv project and lock, so the lock of the Lambda and standard Batch images is untouched). The four CAD files (`cad_formats.py`, `native_cad.py`, `native_cad_entry.py`, `native_cad_deps/requirements.txt`) are in the one build context, so the Lambda and standard Batch images also carry them, unused, and their ids differ from the images before this change; nothing there imports or starts them. The converter's licence terms (NVIDIA Software License Agreement, Product Specific Terms for NVIDIA AI Products, HOOPS Exchange, ODA) are recorded in `additional/notices.md` and `NOTICE.md` and state no position on hosted or multi-user use. A CAD template registered by an earlier deployment stays listed after its switch is turned off (the importer never deletes a template); a run then fails at launch naming the switch, and an administrator deletes the template (the pipeline is not a system pipeline), as the 3D conversion page and the configuration reference say. Claude Code counterpart: `backendPipelines/CLAUDE.md`, "3D Basic Conversion native CAD worker".

**3D Basic Conversion Batch tier (#1732).** `conversion/3dBasic/constructs/conversion3dBasicBatchTier-construct.ts` is created inside `Conversion3dBasicConstruct` only when `useConversion3dBasic.batchTier.enabled`; with it off nothing is added and the registration is unchanged. It holds one Fargate compute environment (`maxvCpus` 128, in the isolated pipeline subnets with the pipeline security group), one queue, ONE job definition (the Dockerfile's `batch` target, the same `ENABLE_STEP_INPUT` build argument as the function image, 200 GiB of ephemeral storage, no ECS init process (`batch_entry.py` is the task's PID 1, non-dumpable and reaping orphans), `AWS_REGION` and `AWS_DEFAULT_REGION` set, infrastructure-fault retry only), the job and execution roles, the vended container log group, the state machine and the five launcher Lambdas (`lambdaBuilder/conversion3dBasicLauncherFunctions.ts`). The three sizes (4 vCPU / 30 GiB, 8 / 60, 16 / 120, capped by `batchTier.maxMemoryGiB`) are one `StateTimeoutBatchSubmitJob` state each (`ConversionBatchJob`, `ConversionBatchJob8Vcpu`, `ConversionBatchJob16Vcpu`) that override vCPU and memory and tag the job with the pipeline job tags (`vams:pipeline` `conversion3dBasic`). `constructPipeline` registers the container log under the one state the run is routed to, from `BATCH_STATE_NAMES`, the memory-to-state map `JobSizeChoice` routes on (all three submit one job definition, so they share one stream prefix). The state machine tries the converter Lambda first (`ConversionLambdaAttempt`, `allowEscalation` true unless the input configuration forces `lambda`), branches on `$.attempt.Payload.escalate` (`EscalateChoice`), runs `selectJobSize` and `constructPipeline`, then the Batch state, and every failure goes through `pipelineEnd`, the only place that answers the workflow's task token. Each state's `stateTimeout` (the attempt bound of 4 h 15 min plus 1 h in RUNNABLE) renders as its `TimeoutSeconds`. The state machine logs at level ALL with `includeExecutionData: false` (`stateMachineLogs`): the execution input carries the workflow's task token (`externalSfnTaskToken`), which must not persist in a log group (test: `conversion3dBasicBatchTier.test.ts`). The job role has NO `states:` action (the task token never enters the job), reads the asset buckets and the auxiliary bucket, and writes only `<baseAssetsPrefix>pipelines/*/output/*`. The registration passes `executionConfigOverrides` (`waitForCallback` Enabled, `taskTimeout` 23400) and the launcher's name only when the tier is on, so toggling re-registers the pipeline and VAMS redeploys the workflows that reference it. Tests: `infra/test/pipelines/conversion3dBasicBatchTier.test.ts`. A `batchTier` flag appears in `isolatedSubnetBatchFlags` of `vpcEndpointsAndAuthGrants.test.ts`.

The 3dBasic pipeline and the SYSTEM GenAI metadata pipeline's four image functions deploy as
`lambda.DockerImageFunction`. Three
settings name the instruction set and must agree: `FROM --platform=linux/amd64` in the Dockerfile,
`platform: Platform.LINUX_AMD64` on the image asset, and `architecture: lambda.Architecture.X86_64` on the
function. Every tracked Dockerfile with a constant `FROM --platform=` (pipeline images and `infra/config/docker/Dockerfile-customDependencyBuildConfig`) starts with the BuildKit parser directive `# check=skip=FromPlatformFlagConstDisallowed` on line 1, above the copyright header (Docker documents a directive after a comment as a comment; line 1 works with every BuildKit version), so image builds do not warn about the intended pin; `infra/test/pipelines/dockerfilePlatformCheckDirective.test.ts` fails a file without it (#435). `infra/test/pipelines/t1LambdaContainerImageArchitecture.test.ts` fails any `PackageType: Image`
function without `Architectures: ["x86_64"]` in all three templates. Lambda also rejects an image pushed as
an OCI image index (`InvalidImage` / unsupported media type). The pinned AWS CDK CLI (2.179.0 and later)
runs `docker build` for image assets with `BUILDX_NO_DEFAULT_ATTESTATIONS=1`, so Docker's default
provenance attestation is not attached on any image store; anything that builds or pushes these images
outside the CDK CLI must pass `--provenance=false`.

#### **CodeBuild Image Tag Coordination**

A pipeline whose image is built by AWS CodeBuild pushes and consumes ONE content-addressed tag. The
construct supplies `IMAGE_TAG` to the project's `environmentVariables` from `sourceAsset.assetHash`,
and the pull site names that same value; a shared compute construct takes it as one prop together with
the repository (`ecrImage` on `batch-fargate-pipeline.ts`, `codeBuildImage` on
`batch-gpu-pipeline.ts`) so the tag cannot be omitted while the repository is supplied. A construct
that builds one source tree for more than one architecture (the CAD STEP agent: arm64 for the AgentCore
Runtime, amd64 for Fargate) passes the build platform as `contentImageTag`'s second argument, so the tag
carries the architecture (`<hash>-arm64`, `<hash>-amd64`) and a runtime switch cannot replace the digest
behind a tag the previous consumer still names. The buildspec
must not default `IMAGE_TAG` — it fails the build when the project supplied none, because a default
pushes a tag the AWS Batch job definition does not name and the deploy still reports success, with
every execution then failing `CannotPullContainerError`. `:latest` is pushed alongside solely as the
`--cache-from` alias, since a content-addressed tag never pre-exists and a cold cache adds hours to a
GPU image build. Coverage: `infra/test/pipelines/codeBuildImageTagCoordination.test.ts` and the
immutable-tag block of `infra/test/pipelines/containerBuildSources.test.ts`.

A consumer that validates the image when it is CREATED needs the build to be synchronous from
CloudFormation's point of view. An AWS Batch job definition accepts a tag that does not exist yet (the
job fails at start), so the Batch pipelines start the build from a fire-and-forget custom resource; an
Amazon Bedrock AgentCore Runtime rejects `CreateAgentRuntime` for a missing tag, so a fresh deploy that
creates it in parallel with the build always fails. The CAD STEP agent's
`cadStepAgentCodeBuild-construct.ts` is the pattern: a `cr.Provider` whose `onEventHandler` is the shared
build trigger (`code: codeBuildTriggerCode()`, which starts the build and returns `Data.BuildId`) and whose
`isCompleteHandler` polls `codebuild:BatchGetBuilds` on the project until that build is terminal, raising
on a failed or timed-out build. The waiter is `backendPipelines/genAi/cadStepAgent/lambda/imageBuildCustomResource.py`
so the status mapping is unit-tested; it reads `Data.BuildId`, never the physical id, which the shared
trigger leaves at an earlier deployment's value on an Update. Add `node.addDependency(<build custom
resource>)` on every resource that names the tag.

#### **Pinned Upstream Clones in a Container Build**

A container that clones an upstream repository while the image builds clones a FIXED revision:
an `ARG <NAME>_COMMIT=<40-hex>` default, `git checkout --detach` of it, and
`test "$(git rev-parse HEAD)" = "${<NAME>_COMMIT}"` **in the same `RUN`** — a checkout in a later
instruction is a different layer and pins nothing. The resolved id is written into the image and
echoed by the entrypoint, so a run's log names the code it ran. Without the verification step the
pin is decorative: `--build-arg <NAME>_COMMIT=main` checks out a moving ref and the build still
succeeds. The same holds for `COPY --from=<image>:<tag>` and for any installer URL that omits a
version. Coverage: the `UPSTREAM_CLONE_DOCKERFILES` block of
`infra/test/pipelines/containerBuildSources.test.ts`, which names the Dockerfiles explicitly because
a `**/Dockerfile` glob passes locally and fails in CI on the gitignored splat Dockerfile.

#### **Pinning a Container's Dependencies**

Install a container's dependencies so that two builds of one commit ship the same code. `backendPipelines/preview/3dThumbnail/container/Dockerfile` is the worked example:

-   Python packages come from the hashed `uv export` of the directory's `uv.lock` (direct dependencies are in `pyproject.toml`; the export's header carries the command that regenerates it), installed with `pip install --require-hashes --only-binary :all:`. The export is `requirements.txt`, or `requirements.lock` where the Dockerfile installs that name (CAD STEP agent, video SOP BOM, zip archive, coordinate transform, Potree and Isaac Lab training): the CI audit regenerates it from the lock and fails on a difference, so no second, hand-made source of versions exists.
    -   A Lambda container image follows the same rule: the SYSTEM GenAI Blender image (`system/genAiMetadata/containers/blender/Dockerfile`) and media image (`system/genAiMetadata/containers/media/Dockerfile`) install their hashed `requirements.txt`, and the 3D render Lambda image (`preview/3dThumbnail/container/Dockerfile.lambda`) the hashed `lambdaImage/requirements.txt` (its own uv project, because it needs other versions than the Fargate image), with `--require-hashes --only-binary=:all:`. The Potree PDAL image installs `requirements.lock` into the interpreter its entrypoint runs; its conda build environment comes from `pdal-build.explicit.txt` and is outside the lock.
    -   An image whose Python set is decided by an upstream repository's own requirements installs from one hashed lock per image, of the image's WHOLE installed set (the Image to 3D images, `genAi/imageTo3d/container/locks/<model>/`: `pyproject.toml`, `uv.lock`, the hashed exports `requirements.lock`, `requirements-build.lock` and `requirements-gpl.lock`, `frozen-set.txt`, `out-of-lock.json` and `upstream/*.recorded`). The set comes from a build of the image before the lock existed (`pip freeze --all`, kept as `frozen-set.txt`; for SAM 3D, whose development image no longer built, from uv's resolution at the `exclude-newer` cutoff in its `pyproject.toml`) and is written into `pyproject.toml` as `constraint-dependencies` by `locks/tools/sync_constraints.py`, so the lock reproduces the shipped versions and nothing moves unless `relock.md`'s "Move something on purpose" moves it. A dependency the image never runs is left out with an `override-dependencies` entry `"<name> ; sys_platform == 'never'"` (no platform matches it, so uv drops the package and everything only it needs) and a comment naming why it is unused, and the Dockerfile imports the modules a job runs at build time so leaving out a package the job needs fails the build: Stable3DGen leaves out gradio, which only the upstream demo `app.py` imports, and so installs pillow 13. One shared lock cannot do this: a shared file installed after upstream's own requirements moved numpy, pillow and scipy under images that compile extensions against them. The Dockerfile installs the build lock, then the main lock (`--require-hashes --no-deps`, torch from the explicit PyTorch index with `--extra-index-url`), then the GPL pair only when `ENABLE_GPL_MESH_REPAIR` is `true`; packages built from a pinned clone (torchmcubes, nvdiffrast, utils3d) are listed in `out-of-lock.json` and installed with `--no-deps --no-build-isolation`; a clone whose files carry no hash of their own (utils3d) also records `treeSha256` there, which the Dockerfile compares with the SHA-256 over the clone's tracked files; a prebuilt wheel (the TRELLIS.2 flash-attn wheel) is a `name @ <wheel URL>` line of the lock under the audit's allowed prefix, and the CUDA index of torch is per image (cu128, cu124 for TRELLIS.2, cu121 for SAM 3D). SAM 3D also locks its conda environment: `conda-explicit.txt` is upstream's `environments/default.yml` with `#sha256:<hex>` on every package line (micromamba 1.5.8 verifies it and refuses a mismatch; a line without one would install unchecked, so the Dockerfile fails on it), and kaolin, which PyPI does not carry, is NVIDIA's wheel checked by its SHA-256 (`wheelSha256` in `out-of-lock.json` instead of a commit). The shared `container/requirements.txt` and `vams_utils/requirements.txt` are gone; the container and benchmark test suites install the shared pipeline dependencies from the `imageto3d` group of `backendPipelines/ci/uv.lock` (`requirements-imageto3d.txt`, named in `ci/suite-settings.json`). Right after the upstream clone `locks/tools/check_upstream_requirements.py` compares the clone's requirements files (and SAM 3D's environment file) with the recorded copies, and after the last install `locks/tools/check_installed_set.py` plus `pip check` fail the build on any package that is missing, extra or at another version. Before any image is built, `locks/tools/check_resolvable.py` resolves each image's three exports together with the packages' real metadata (a hash-checked dry-run install, `uv pip install --dry-run --require-hashes` with the build lock as `--build-constraints`, for the image's Python, `x86_64-manylinux_2_35` and its PyTorch index; `uv pip compile` ignores `--hash` pins, so a source distribution the resolution builds, and the backend it is built with, would otherwise run unchecked), so an `override-dependencies` pin that a locked package's own requirements forbid, which `uv lock` accepts but `pip check` refuses, fails in CI (`container/tests/test_lock_exports_resolve.py`, marked `network`: an index that cannot be reached is retried once and then skips the image with uv's message, so only a conflict or another uv error fails). A package with a local version label (`torch==2.10.0+cu128`) is audited as its public release. `infra/test/pipelines/imageTo3dLocks.test.ts` holds each converted image to this; re-lock steps are in `genAi/imageTo3d/container/locks/tools/relock.md`.
    -   A container built on a vendor base image that ships its own Python packages (the Isaac Lab image, `simulation/isaacLabTraining/container/`) is a uv project whose `pyproject.toml` holds the base image's frozen package set (`base-constraints.txt`, the `pip freeze` of the digest-pinned base image) as `constraint-dependencies`, so the hashed `requirements.lock` export never changes a package the base ships. Regenerate `base-constraints.txt`, then the `pyproject.toml` constraints, then `uv lock` and the export, whenever the base image digest moves. MoviePy 1.0.3 publishes no wheel, so the Dockerfile builds it from its hashed source archive (`--no-binary moviepy`) with `--no-build-isolation`: the build uses the setuptools the base image ships, which `base-constraints.txt` pins, instead of a build environment fetched from PyPI without hashes.
-   npm tools come from a committed `package-lock.json`, installed with `npm ci`.
-   A release tarball (Node.js) is downloaded at a fixed version and its SHA-256 is checked in the same `RUN`.
-   Compilers and build tools stay in a builder stage; the runtime stage copies only the installed results, from the same digest-pinned base image.
-   Each stage's package-install `RUN` runs `apt-get update && apt-get upgrade -y` before `apt-get install -y --no-install-recommends` and removes the package lists in the same layer. The digest pin fixes the Debian packages at the day the digest was built, so the upgrade is what brings in the security updates published since; AWS Batch on AWS Fargate patches the host, not the image. `backendPipelines/preview/3dThumbnail/container/tests/test_thumbnail_dockerfile_security_updates.py` holds both stages to it.
    -   Debian packages are the exception to "the same code": the upgrade layer takes what Debian has published on the build day, so two builds of one commit can differ in Debian patch level, and the build log's `apt-get upgrade` lines list what moved.
    -   A deployed image takes later Debian updates only when the container directory changes and the build runs on a cold cache: `ecs.AssetImage.fromAsset` skips the build when the directory's asset hash is already in the CDK bootstrap ECR repository, and Docker reuses the cached upgrade layer, whose instruction and digest-pinned parent do not change and which comes before every `COPY`. To take new updates deliberately, move the digest, or rebuild with `--no-cache` after a change to the container directory.
-   The Amazon Linux 2023 Lambda images (`public.ecr.aws/lambda/python:3.12`: 3D Basic Conversion, the 3D thumbnail `Dockerfile.lambda`, the SYSTEM GenAI metadata Blender and media images) do not run a blanket upgrade. Their `dnf` is locked to the Amazon Linux release the digest was built from, so the security updates come from moving the digest. A package whose update is in a later release only is upgraded by name from one named release (`dnf upgrade -y --releasever=<2023.x.yyyymmdd> <packages>`), which keeps two builds of one commit on the same packages; drop those names once the digest carries the versions. `backendPipelines/tests/test_lambda_image_named_release_upgrades.py` holds each `dnf`, `microdnf` or `yum` command of a `RUN` in every Lambda-base Dockerfile to it, in shell or exec form and also behind `env`, `sh -c` or `bash -c`: each upgrade names one dated release (no `latest`) and exact package names (no blanket upgrade, no `distro-sync`), any other command that sets `--releasever` (an `install`, say) names a dated one, and an option the test does not know, written before the command word, fails it rather than being read as the command. It reads simple commands only: not a `RUN` heredoc, a subshell, an `if` or `{ }` block, a shell option before `-c` (`sh -o pipefail -c`), or other wrappers such as `nice`, `timeout` or `xargs`.
-   The Ubuntu images on NVIDIA bases (Isaac Lab training, `backendPipelines/simulation/isaacLabTraining/container/`, and the Cosmos images, `backendPipelines/genAi/nvidia/cosmos/{3/container,predict/containerv2.5,reason/container,transfer/container}/`, the runtime stage of FoundationFlow, `backendPipelines/genAi/nvidia/foundationflow/container/`, and GR00T, `backendPipelines/genAi/nvidia/gr00t/containerN1.7/`, all on Ubuntu 24.04) take their security updates (glibc and shadow) as one `RUN` that pins them; in the Cosmos images it follows the system-dependency install. The step writes a sources file holding one `https://snapshot.ubuntu.com/ubuntu/<YYYYMMDDTHHMMSSZ> <codename>-security main` entry per dated snapshot and points both `apt-get` commands at that file alone (`-o Dir::Etc::SourceList=<file> -o Dir::Etc::SourceParts=-`), so the step reads no other apt host; for each pinned source package it upgrades every installed package built from it (read with `dpkg-query`, selected on the installed status whatever the want flag, so a held package stops the build: apt changes no held package under `-y`) to the exact fixed version with `--only-upgrade`, removes the package lists, fails the build when the installed package names differ from those before the step (it adds and removes nothing), and then fails it with `dpkg --compare-versions <installed> ge <fixed>` when a package is below its fix. A dated snapshot is a fixed package set, like a named Amazon Linux release; the live archive lists only its newest version, so an exact pin against it would fail once Ubuntu publishes a later one. Move the version and the snapshot timestamp together, to a snapshot that lists the version. A moved version or snapshot meets the repository's 7-day release-age rule (`min-release-age = 7` in `.npmrc`, `exclude-newer = "7 days"` in the uv projects): the version was published to the `-security` pocket at least 7 days before the timestamp of a snapshot that lists it. The step reads a second snapshot only when no single one lists every pinned version at that age (Isaac Lab: glibc 2.39-0ubuntu8.13 is listed up to 2026-12-23 only, shadow 1:4.13+dfsg1-4ubuntu3.4 reached 7 days after that); apt takes a version from the first entry that lists it, so the newer snapshot comes first and each package is fetched from a snapshot that meets the age rule for it. Go back to one snapshot when one lists every pinned version. Drop a package's pin once the base digest carries its fix: with such a digest the pin no longer upgrades anything, and against a newer version it is a downgrade, which apt refuses under `-y`, so the build fails. `backendPipelines/tests/test_ubuntu_image_snapshot_upgrades.py` holds both images to it, the snapshots, the exact text of the sources entries, the selections, the empty-selection guards, the package-name check and the floors' failing branches included.
-   A package manager used only to install a tool is removed in the builder stage, in the `RUN` that used it, so the runtime image does not ship it: npm, npx and corepack arrive with the Node.js tarball and are deleted after `npm ci` installs `splat-transform`, because the pipeline runs only `node`. The same test file holds the Dockerfile to it.
-   A conda environment comes from conda's explicit format (one package build per line with its SHA-256, `conda list --explicit --sha256`), created with `conda create --file`, which installs without a solve: `backendPipelines/preview/pcPotreeViewer/container/pdal-build.explicit.txt`, whose header holds the command that regenerates it. `infra/test/pipelines/pipelineImageLocks.test.ts` holds the pip-locked and conda-locked images to their locks.
-   Every base image is pinned by digest, whatever its registry (Docker Hub, `public.ecr.aws`, `nvcr.io`), and every `git clone` checks out a 40-hex `ARG` with `git checkout --detach`, verifies it with `test "$(git rev-parse HEAD)" = "${ARG}"` and records `VAMS_UPSTREAM_COMMIT`, in one instruction. `infra/test/pipelines/containerBuildSources.test.ts` (the build-pin guard) asserts the digest for every Dockerfile under `backendPipelines/` (each `FROM`, `COPY --from=<image>` and `ARG`-supplied base) save the exemptions it names with their reasons, the clone pin for the images it names, and that every download in the Image to 3D images is checked with `sha256sum -c` in the same instruction.
-   HuggingFace repositories (Image to 3D) are pinned too: `backendPipelines/genAi/imageTo3d/container/hfguard/hf_pins.py` maps every repository a model, a background-removal backend or an upstream library loads to a commit, and its guard holds `huggingface_hub`'s `hf_hub_download` and `snapshot_download` to those commits in the container process and, through the `sitecustomize` beside it that `run_upstream` puts first on `PYTHONPATH`, in every upstream process. A call with no revision or `main` gets the pin; a repository with no pin, or a request for another revision, is refused. The guard is what covers the loads VAMS does not write, such as a library fetching an encoder's configuration. A new model or backend adds its repositories, and the ones its library loads on its own, to that table; `tests/test_hf_pins.py` fails for a declared repository with no pin, and a run fails naming any other. `trust_remote_code` runs the pinned commit's code, so read a new commit's code files before moving its pin.

#### **Retrying a Fargate Job on Infrastructure Faults**

`BatchFargatePipelineConstruct` takes an optional `retry` (`attempts` 1-10, at most five `evaluateOnExit` rules); without it the job definition keeps `retryAttempts: 1` and no rules. `infrastructureFaultRetry(attempts)` retries only an attempt whose task failed to start (ephemeral storage or network interface provisioning timed out, `CannotPullContainerError`) and ends the job on any other failure; AWS Batch retries an attempt no rule matches, so the list ends with EXIT rules on `*`. The SYSTEM GenAI metadata render job is the one user today. Tests: `infra/test/pipelines/batchFargateJobRetry.test.ts`.

#### **Size-Tiered Fargate Compute**

One job definition, one Batch state per tier. The 3D thumbnail pipeline is the worked example
(`infra/lib/nestedStacks/pipelines/preview/3dThumbnail/constructs/preview3dThumbnail-construct.ts`).
One `BatchFargatePipelineConstruct` job definition is registered at the standard tier's size with
`attemptDuration` = the longest tier's bound; each tier is its own `StateTimeoutBatchSubmitJob` with fixed
`containerOverrides.vcpus` / `memory` (aws-cdk-lib renders them as `ResourceRequirements` `VCPU` /
`MEMORY` in MiB, the form AWS Batch accepts for Fargate — never the deprecated top-level
`Vcpus`/`Memory`), `VAMS_COMPUTE_TIER` and `VAMS_TASK_MEMORY_MIB` (the memory override in MiB, since a
Fargate container cannot read its task's memory from its cgroup) env values and its own `taskTimeout` (the attempt override),
behind a `sfn.Choice` on the tier the lambdas carry in the state. Ephemeral storage is a job-definition property and cannot be
overridden per job, so size it for the largest tier. AWS Batch checks a vCPU/memory override against
the Fargate task sizes only at submit, so every configurable tier size is validated in `getConfig()`
with `isFargateCpuMemory` (`infra/config/config.ts`, mirrored in the ConfigBuilder
`documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts`). Both tier states share
one state bound (queue wait plus attempt) above the longest tier, the state machine timeout covers
that bound, and the `vamsSchema` `taskTimeout` covers the state machine. Each
tier's Batch construct id is a module-level `*_STATE_NAME` literal in the registering lambda, which
registers the container log source of the state its tier routes to. Tests:
`infra/test/pipelines/preview3dThumbnailComputeTiers.test.ts`,
`infra/test/config/preview3dThumbnailComputeTierValidation.test.ts`.

#### **Multi-Job State Machines Submit by the Revision-less Job Definition ARN**

Mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` "Multi-Job State Machines Submit by the Revision-less Job Definition ARN". A deploy that changes a container image replaces its job definition: Batch registers a new revision and the old one is deregistered. `batchJobDefinition.jobDefinitionArn` is the `Ref`, the REVISIONED ARN, so a state machine that submits a second Batch job after a first one finishes (the Potree viewer's PDAL then Potree) fails that submit for every run spanning such a deploy. Such a state machine passes `arn:${ServiceHelper.Partition()}:batch:${region}:${account}:job-definition/${pipeline.batchJobDefinitionPhysicalName}` instead (`BatchFargatePipelineConstruct.batchJobDefinitionPhysicalName` is the literal base-plus-hash name); Batch runs the latest ACTIVE revision, and `BatchSubmitJob`'s own `batch:SubmitJob` grant on `job-definition/*` already covers it. A single-job state machine has submitted before any deploy can replace its definition and keeps the `Ref`. Test: `infra/test/pipelines/pcPotreeViewerJobDefinitionRevision.test.ts`.

#### **A Batch State Bounds Its Own Queue Wait (`StateTimeoutBatchSubmitJob`)**

An attempt's clock starts when the job leaves the queue, and `tasks.BatchSubmitJob` renders
`taskTimeout` as the SubmitJob attempt-duration override while forcing the state's `TimeoutSeconds` to
undefined. A Batch state built with it is bounded only by the state machine timeout, and an
execution-level `States.Timeout` skips every Catch, so `pipelineEnd` never reports and the run waits out
the parent's `taskTimeout`. A `.sync` Batch state therefore uses `StateTimeoutBatchSubmitJob`
(`infra/lib/nestedStacks/pipelines/constructs/stateTimeoutBatchSubmitJob.ts`), whose `stateTimeout`
renders as the state's `TimeoutSeconds` and is caught like any other error (`taskTimeout` there is still
the attempt override). Nest the chain: attempt duration ≤ the state bound; the state bound plus 15
minutes (the two 5-minute Lambda states around it) ≤ the state machine timeout; the state machine
timeout < the `vamsSchema` `taskTimeout`, which starts before the execution does. A
`WAIT_FOR_TASK_TOKEN` Lambda state that submits the job itself (coordinate transform, COG conversion)
bounds the wait with `taskTimeout`, which renders as the state's `TimeoutSeconds` there. Step Functions ends a `.sync` job
when the state's own bound fires (on a deployed stack, a job still queued at the bound gets `TerminateJob` from
the state machine role in the same second), so for a `.sync` state the pipelineEnd terminate is a backup; a
job a Lambda submitted under a token wait has no owner after the wait times out, so there the pipelineEnd is
what ends it. Either way the state's pipelineEnd ends the run's job itself:
`grantBatchStateTimeoutCleanup` gives it `BATCH_JOB_QUEUES` (every queue the state submits to),
`batch:ListJobs` and `batch:TerminateJob` on `job/*`, and its handler's `end_batch_job_after_state_timeout`
terminates the unfinished job with the run's job name on `States.Timeout`. Image to 3D, Video SOP/BOM, the
3D thumbnail tiers, Potree, the 3D Basic Conversion Batch tier and the SYSTEM GenAI metadata pipeline's
`FargateRenderJob` use it (the 3D Basic `pipelineEnd` does not end the job after a state timeout, so Step
Functions' end of the `.sync` job at the bound is the only one there); the NVIDIA, splat toolbox and
metadata labeling constructs predate it. `FargateRenderJob` is the one whose Catch does not lead to
`pipelineEnd` directly: it writes `$.renderError` and goes to `RenderDegradePass`, the run continues
attributes-only through three 15-minute Lambda states, so its bound leaves 50 minutes inside the 5-hour
state machine rather than 15, and its `pipelineEnd` ends the job from `$.renderError` (job name
`SystemGenAiMetadata-<jobName>`) whether or not the run then fails. Tests: `infra/test/pipelines/batchStateTimeoutChain.test.ts`,
`backendPipelines/tests/test_pipeline_end_ends_timed_out_batch_job.py`.

#### **Every Job a Pipeline Starts Carries the Pipeline Job Tags**

Mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` "Every Job a Pipeline Starts Carries the Pipeline Job Tags". Every AWS Batch job and Amazon ECS task a VAMS pipeline starts carries `vams:stackname` (the deployment's `config.env.coreStackName`) and `vams:pipeline` (one value per pipeline construct, `VAMS_PIPELINE_TAG_VALUES` in `constructs/pipelineJobTags.ts`). A later release scopes each pipeline role's `batch:TerminateJob` / `ecs:StopTask` to these tags with `aws:ResourceTag`, so a job submitted without them is one that release cannot reach. Nothing restricts a permission yet. Keep every value stable and a valid Kubernetes label value. A pipeline that an add-on's stack builds takes its value from `ADDON_PIPELINE_TAG_VALUES` (`infra/common/addonPipelineTagValues.ts`); the core list names no add-on, and the test reads both lanes.

-   **A Step Functions Batch state** is a `TaggedBatchSubmitJob` (or `StateTimeoutBatchSubmitJob`, which extends it) with `jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.<pipeline>)`, never a plain `tasks.BatchSubmitJob`. aws-cdk-lib renders `tags` as the SubmitJob `Tags` but grants only `batch:SubmitJob`, and AWS Batch evaluates `batch:TagResource` when a submit carries tags, so the subclass registers that grant on the state machine role: `job/*`, `job-definition/*` and `job-queue/*` in the account and Region (Batch authorizes the tagging against the job definition and job queue the submit names as well as the new job, and a job id is generated at submit), with `aws:RequestTag` and `aws:TagKeys` conditions that allow only the two tags with this pipeline's values. A grant on `job/*` alone passes synth and the unit tests and is refused at the first live submit.
-   **A Lambda that submits a Batch job itself** gets `configureLambdaBatchJobTagging(fn, tags)` in its construct: the tags as the `PIPELINE_JOB_TAGS` JSON environment variable, the same scoped grant, and its cdk-nag reason. The handler reads `PIPELINE_JOB_TAGS` at import and sets `submit_params["tags"]` when it is non-empty (`backendPipelines/CLAUDE.md` "Tagging the Jobs a Pipeline Submits").
-   **An ECS RunTask state** keeps `propagatedTagSource: ecs.PropagatedTagSource.TASK_DEFINITION`, and the construct calls `tagEcsTaskDefinition(taskDefinition, tags)`. The tags reach each task by propagation, which sends no tags in the RunTask request, so no `ecs:TagResource` grant is needed. Do not also send them in RunTask: a task's tag keys must be unique.
-   **A Kubernetes Job** (RapidPipeline EKS) gets `pipelineJobLabels(...)` as the `PIPELINE_JOB_LABELS` JSON environment variable of the function that builds the manifest, which spreads it into the Job's and the pod template's labels (`vams/pipeline`; a label key's name part cannot contain `:`).
-   AWS Batch and Amazon ECS tag on create in the commercial, GovCloud and EU Sovereign partitions alike; the grant renders through `ServiceHelper.Partition()`.

Test: `infra/test/pipelines/pipelineJobTags.test.ts` reads every pipeline source (a disabled pipeline counts) and fails on a plain `tasks.BatchSubmitJob`, an ECS RunTask without a tagged, propagating task definition, a Lambda `submit_job` without `PIPELINE_JOB_TAGS` or without its construct's `configureLambdaBatchJobTagging`, and a Kubernetes Job without the label. Operator documentation: `documentation/docusaurus-site/docs/pipelines/overview.md` "Job Tags".

#### **NVIDIA FoundationFlow Nested Stack**

Mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` "NVIDIA FoundationFlow Nested Stack" (`infra/lib/nestedStacks/pipelines/genAi/nvidia/foundationflow/`). `foundationFlowBuilder-nestedStack.ts` (`FoundationFlowBuilderNestedStack`) is built by the pipeline builder when `app.pipelines.useNvidiaFoundationFlow.enabled` is true, in the private pipeline subnets. It shares nothing with the Cosmos nested stack: `constructs/foundationFlowCommon-construct.ts` gives it its own model cache bucket (RETAIN, like the Cosmos and GR00T ones) and EFS file system (mounted on each instance at `/mnt/efs/foundationflow-models`), `constructs/foundationFlowCodeBuild-construct.ts` builds its image when `useCodeBuild` is on, and `constructs/foundationFlow-construct.ts` with `lambdaBuilder/foundationFlowFunctions.ts` is the pipeline. It is not in the Cosmos nested stack because its resources together with the Cosmos models would take that template past CloudFormation's 1,000,000-byte limit (`infra/test/api/nestedTemplateSizeGuard.test.ts` builds both in its NVIDIA GPU cell); a new GPU model that is not a Cosmos model gets a stack of its own the same way. Its compute environment always scales to zero (the block has no warm-instance option), its security group allows egress only on TCP 443 and to the EFS security group on TCP 2049, and `infra/config/config.ts` `validateFoundationFlowConfig()` requires `acceptNvidiaNonCommercialLicense` and refuses `g4dn`, `p3` and `p3dn` types and a type too small for the pair job (`FOUNDATIONFLOW_JOB_VCPUS` and `FOUNDATIONFLOW_JOB_MEMORY_MIB` against `ISAAC_LAB_CAPABLE_INSTANCE_SPECS` and `estimatedRegisteredMemoryMiB()`, so `g5.xlarge` and `g6.xlarge` are refused); the construct's job definition reads the same `FOUNDATIONFLOW_JOB_*` constants, and the ConfigBuilder mirrors the check (`foundationflow-instancetypes-size`); its state machine log group carries the custom name `/aws/vendedlogs/VAMSstateMachine-FoundationFlow-foundationFlowV1<hash>`. Tests: `infra/test/pipelines/foundationFlowStack.test.ts`, `infra/test/config/foundationFlowConfig.test.ts`.

#### **The HuggingFace Token Secret of a GPU Pipeline**

Mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` "The HuggingFace Token Secret of a GPU Pipeline" (`infra/lib/nestedStacks/pipelines/genAi/nvidia/customResources/huggingFaceTokenSecret.ts`). Cosmos Predict, Reason and Transfer, FoundationFlow, Cosmos 3, GR00T and Image to 3D build their token secret through `requireHuggingFaceTokenSecret()` / `huggingFaceTokenSecret()`, never with their own `new secretsmanager.Secret`. The token comes from the literal `huggingFaceToken` (the helper creates the secret and the populate custom resource, with each construct's own construct ids so an upgrade keeps its logical ids) or from `huggingFaceTokenSecretArn`, the complete ARN of a secret the operator owns (`Secret.fromSecretCompleteArn`: no secret, no populate Lambda, nothing written, so a rotated value survives a deploy). `validateHuggingFaceTokenSource()` in `config.ts` refuses both and, when a token is needed, neither; Image to 3D needs none when only `blenderagent` is enabled (that model's job definition gets no `HF_TOKEN`, and the helper returns `undefined`). Read access goes through the result's `grantRead(role)` on the ECS execution role: `GetSecretValue` on that one ARN plus, with the deployment CMK on, `kms:Decrypt` on that key conditioned on `kms:ViaService` Secrets Manager and `kms:EncryptionContext:SecretARN` equal to the secret. The `kms:ViaService` value is built from the deployment Region, so the secret must be in the deployment Region (replicate it there for a token held elsewhere). The ARN is the recommended source and the docs lead with it; the literal keeps working, and `validateHuggingFaceTokenSource()` prints a `Configuration Warning` for each enabled pipeline that sets it (the value passes through synthesis into the populate Lambda's code asset), mirrored by the ConfigBuilder's `<prefix>-hf-token-literal-warn` rules. Tests: `test/pipelines/hfTokenSecretArn.test.ts`, `test/config/hfTokenSourceConfig.test.ts`.

#### **GR00T Fine-Tune Models**

Mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` "GR00T Fine-Tune Models".

`Gr00tBuilderNestedStack` creates the GR00T N1.7 fine-tune construct (`Gr00tFinetuneConstruct`, construct id `Gr00tFinetuneN17`) when `app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B` is enabled, from its profile in `GR00T_FINETUNE_MODELS` (`gr00tFinetune-construct.ts`: config key, container and vamsSchema directory (`containerN1.7`, `vamsSchemaN1.7`), pipeline id, `GR00T_MODEL_VERSION` of the vamsExecute function, state machine log group name segment, instance Name tag). It shares `Gr00tCommonConstruct` (model cache bucket, EFS) and, with `useCodeBuild`, `Gr00tCodeBuildConstruct` builds its repository and project (`finetuneN17Repo`, key `gr00t-finetune-n1-7`, stack output `Gr00tFinetuneN17CodeBuildProject`). v2.8.0 removed GR00T N1.5 (profile `gr00tN1_5_3B`, construct `Gr00tFinetune`, CodeBuild key `gr00t-finetune`); the N1.7 construct id, CodeBuild key and output keep the names they had beside N1.5, so removing N1.5 from a deployment that ran both deletes only N1.5 logical ids. Do not rename them: a new id replaces every N1.7 resource. `getConfig()` refuses an enabled N1.5 block (`GR00T_N1_5_REMOVED_ERROR`) and drops a disabled one, so no construct reads it. The vamsExecute Lambda source reads `GR00T_MODEL_VERSION`, which the construct always sets to `N1.7`. A new model adds a profile, a `modelsFinetune` key (interface, defaults incl. the partial-block backfill, `GPU_INSTANCE_TYPE_LISTS`, validation, ConfigBuilder) and its pipeline-builder function-name export.

#### **Read Bits on COPY'd Source in a Non-Root Container**

A pipeline container that drops to a non-root `USER` runs `RUN chmod -R a+rX <path>` on the line
immediately after every `COPY` of source it will read:

```dockerfile
COPY ./preview_pipeline /app/preview_pipeline
RUN chmod -R a+rX /app/preview_pipeline
...
USER appuser
```

`docker COPY` preserves the build host's umask and copies the files root-owned. A hardened build
host — umask `077` (the STIG default on RHEL and Amazon Linux) or `027` (locked-down CI) — therefore
produces root-owned `600`/`640` files the non-root user cannot read, and Python raises
`PermissionError: [Errno 13]` at import. It is NOT `ModuleNotFoundError`: the directory is recreated
`0755`, so the package is traversable and found, but its files are unreadable. This is invisible at
build time — the image builds green and fails only at container runtime, and only for images built on
such a host. The Batch job definition sets no user override, so the image's `USER` is what runs.
`a+rX` grants world-read on files and traverse on directories without adding an execute bit to plain
files. `COPY --chown=<user>` is NOT sufficient — it makes the file readable by that one owner while
the mode stays restrictive. Worked examples: `backendPipelines/preview/3dThumbnail/container/Dockerfile`
and `backendPipelines/conversion/coordinateTransform/container/Dockerfile`.

#### **Write Ownership in a Non-Root Container**

Before `USER`, the Dockerfile gives that user every folder the container writes at run time: the
entrypoint's output folders and the working directory of every subprocess it starts, because
upstream tools write relative to it, both into folders they create there and as plain files. `/tmp`
(Ubuntu's `1777`) and the user's `$HOME` are fine; a folder the base image copied root-owned is not.
A working directory that also holds upstream sources is not `chown`ed: it gets the user's group and
mode `1775` (`chgrp <group> <dir> && chmod 1775 <dir>`, the `/tmp` model), so the user can create
entries while the sticky bit stops it renaming or deleting the root-owned ones.

The Isaac Lab image is the example (#1312, #1669). `__main__.py` runs `./isaaclab.sh train` and `play`
with `cwd=/workspace/isaaclab`, which `nvcr.io/nvidia/isaac-lab:3.0.0` gives to its own user (uid 1000)
with mode `0755`. Hydra creates its run folder at `outputs/<date>/<time>` relative to that directory,
training writes its run under `logs/<library>/...`, and the AutoMate tasks download their asset JSON and
meshes into `./` while the environment is built. The Dockerfile runs its build steps as `USER root` (the
base image runs as `ubuntu`) and ends with `USER 10000:10000`. It creates `logs` and `outputs` for the
user and makes `/workspace/isaaclab` itself group `vams`, mode `1775`; `isaaclab.sh`, `scripts/` and
`source/` stay owned by the image's user. The user needs a passwd entry (`useradd`), because torch calls
`getpass.getuser()` and raises `KeyError` for a uid with none, and the Warp, CUDA and XDG caches point
under `/home/vams`. Python is `/opt/isaaclab-venv/bin/python` (not on the base `PATH`; the Dockerfile puts
it first), with a world-writable `site-packages` for custom environment installs and a group-writable,
sticky `bin`. Paths a tool derives from an input count too: `play` writes its video beside the
`--checkpoint` it is given (rl_games and skrl one folder above it), so the container downloads the
policy two folders below its owned log root (`EVALUATION_POLICY_PATH`) and creates that folder first.
`simulation/isaacLabTraining/container/tests/test_isaaclab_nonroot_write_paths.py` reads the working
directory from the pipeline's own `run_isaac_lab` call, parses the Dockerfile's `mkdir`, `chown`,
`chgrp` and `chmod` lines before the final `USER`, and fails when a write is not possible as the runtime
user, when the working directory is group-writable without the sticky bit, or when the Dockerfile's
`ISAAC_LAB_VERSION` differs from the Isaac Lab release the modelled write paths were read from. Copy
it for a new container that runs an upstream tool as a non-root user.

The Isaac Lab runs take a physics engine, `trainingConfig.physics` (`newton_mjwarp` by default,
`isaacsim_physx`), passed as the last argument `physics=<engine>`. The allowed list exists in four
places (the Lambda's `SUPPORTED_PHYSICS`, the container's `PHYSICS_ENGINES`, and the `PHYSICS` tag's
`enumValues` in the two templates) and `lambda/tests/test_isaaclab_physics.py` and
`test_vams_schema_bundles.py` assert they agree. The Lambda must copy `physics` into the
`trainingConfig` it emits, because it lists the keys it passes on and drops any other. A task that
rejects the engine fails with `Unknown preset(s)`, which `utils/training/task_physics.py` turns into a
message naming the options. A task that lists no physics presets (the Lambda's `TASKS_WITHOUT_PHYSICS_PRESETS`, read from `list_envs`; the container also reads the `Typed preset selector(s)` rejection and runs once more) gets no `physics=` argument and records `physics: task-default`, a value operators cannot set. The container's play process runs in its own session and a timeout kills the group. The image owns `/isaac-sim/kit/{cache,data,logs}` for the runtime user, because Kit's RTX renderer cannot start without them and the PhysX video comes out black. An rsl_rl checkpoint of Isaac Lab 2.x is named and refused before play (`old_rsl_rl_checkpoint_message`). `--headless` does not exist in Isaac Lab 3.0 (`--viz none` replaces it), and
the evaluation process runs under a wall-clock limit (`evaluation_time_limit`).
The time limit is per mode: 28800 s for training and 32400 s for evaluation, in each vamsSchema bundle's `taskTimeout`, in `TASK_TIMEOUT_SECONDS` in `lambda/openPipeline.py` (emitted as `taskTimeoutSeconds`, which the batch task reads as `TimeoutSecondsPath` and `executeBatchJob.py` passes as the Batch attempt duration), with the job definition at the larger value and the state machine at 10 hours. The playback watchdog cap is 27000 s, 1.5 hours under the evaluation limit. `infra/test/pipelines/isaacLabTimeoutChain.test.ts` asserts the chain.

See `backendPipelines/CLAUDE.md`, "A Non-Root Container Owns Every Folder It Writes".

#### **Read an Upstream Tool's Output Layout From Its Source**

What an upstream tool writes is a second thing to read from its source rather than from memory (#1315). Isaac Lab's three RL libraries lay a run out differently (`rsl_rl`: `model_<n>.pt` in the run folder; `rl_games`: `nn/last_*.pth`; `skrl`: `checkpoints/agent_<n>.pt`), and a pipeline that globbed one library's files finished green with an empty `checkpoints/` folder for the others. The layouts live in one table per side: `CHECKPOINT_PATTERNS` in `simulation/isaacLabTraining/container/utils/training/checkpoints.py` (what the container uploads) and `CHECKPOINT_RANKING` in `lambda/openPipeline.py` (which file an evaluation without a `checkpointPath` picks, per library). A lambda test asserts the two agree, and `container/tests/test_checkpoint_layouts.py` builds a log tree per library. An Isaac Lab release bump (the base image tag, `ISAAC_LAB_VERSION`) means re-reading the `isaaclab train` and `play` entry points and a short run of each library at that tag and editing those two tables, not the upload code. The EFS access point mounted at `/mnt/efs/checkpoints` is not written by training today (`train.py` takes no log-root argument and writes under `<cwd>/logs`); only the upload's search roots mention it.

See `backendPipelines/CLAUDE.md`, "A Non-Root Container Owns Every Folder It Writes" (its last paragraph).

#### **Container Lambda Handler Pattern**

A pipeline's VAMS-facing `vamsExecute` Lambda reads its inputs from the workflow manifest, not from the event body. The Step Functions task body (`stepfunctions_builder.py`) carries only the workflow-execution identity, the I/O bucket, the executing-user fields, `inputManifestS3Location`, `inputConfigurationS3Location`, and `TaskToken` when the pipeline is registered with `waitForCallback: "Enabled"`. The handler resolves input files, output paths and asset identity with `manifestHelper.resolve_pipeline_inputs`, then invokes the pipeline's `openPipeline` Lambda, which starts the pipeline state machine (`vamsExecute` → `openPipeline` → `constructPipeline` → container task → `pipelineEnd`). The full pattern — output paths, `assetId` threading, sub-process registration and failure reporting — is in `backendPipelines/CLAUDE.md` and the `/add-pipeline` skill (`.claude/commands/add-pipeline.md`).

```python
# ✅ CORRECT - vamsExecute Lambda (modeled on
# backendPipelines/conversion/coordinateTransform/lambda/vamsExecuteCoordinateTransformPipeline.py)
import os
import json
import boto3
from botocore.config import Config
from customLogging.logger import safeLogger
import manifestHelper

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="VamsExecuteMyPipeline")
lambda_client = boto3.client('lambda', config=retry_config)
s3_client = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', config=retry_config)
OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]  # set by the CDK builder


def abort_external_workflow(error, task_token):
    """Fail the workflow's callback task so it does not wait for its full taskTimeout."""
    if not task_token:
        return
    try:
        sfn_client.send_task_failure(taskToken=task_token, error="MyPipelineError",
                                     cause=str(error)[:256])
    except Exception as e:
        logger.error(f"Failed to send task failure callback: {e}")


def lambda_handler(event, context):
    logger.info("Event", event=event)
    task_token = None
    try:
        if not event.get('body'):
            raise ValueError('Request body is required')
        # The Step Functions task passes the body as a dict; a direct invoke may pass a string
        data = json.loads(event['body']) if isinstance(event['body'], str) else event['body']

        # Capture the token BEFORE resolving inputs, so a manifest read failure is reported
        task_token = data.get('TaskToken')
        if not task_token:
            raise Exception("VAMS Workflow TaskToken not found in pipeline input")

        resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)
        manifestHelper.enforce_single_input_file(resolved)

        # Pass every resolved output path through; never hardcode an empty one
        payload = {
            "inputS3AssetFilePath": resolved['inputS3AssetFilePath'],
            "outputS3AssetFilesPath": resolved['outputS3AssetFilesPath'],
            "outputS3AssetPreviewPath": resolved['outputS3AssetPreviewPath'],
            "outputS3AssetMetadataPath": resolved['outputS3AssetMetadataPath'],
            "inputOutputS3AssetAuxiliaryFilesPath": resolved['inputOutputS3AssetAuxiliaryFilesPath'],
            "assetId": resolved['assetId'],
            "databaseId": resolved['databaseId'],
            "inputMetadataS3Location": resolved['inputMetadataS3Location'],
            "inputConfigurationS3Location": resolved['inputConfigurationS3Location'],
            "orchestrationEventPrefix": resolved['orchestrationEventPrefix'],
            "sfnExternalTaskToken": task_token,
            "executingUserName": data.get('executingUserName', ''),
            "executingRequestContext": data.get('executingRequestContext', ''),
        }

        # openPipeline starts the pipeline state machine named by its STATE_MACHINE_ARN env var
        lambda_response = lambda_client.invoke(
            FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
            InvocationType='RequestResponse',
            Payload=json.dumps(payload).encode('utf-8')
        )
        if lambda_response.get('StatusCode') != 200:
            raise Exception("Invoke Open Pipeline Lambda Failed")
        # A function that raised still returns StatusCode 200; the failure is in FunctionError
        if lambda_response.get('FunctionError'):
            raise Exception(
                "Invoke Open Pipeline Lambda Failed: " + str(lambda_response.get('FunctionError')))

        return {'statusCode': 200, 'body': 'Success'}

    except Exception as e:
        logger.exception(e)
        abort_external_workflow(e, task_token)
        return {'statusCode': 500, 'body': json.dumps({"message": "Internal Server Error"})}
```

The CDK lambda builder sets `OPEN_PIPELINE_FUNCTION_NAME` on `vamsExecute`, grants it `states:SendTaskFailure` and invoke on `openPipeline`, and sets `STATE_MACHINE_ARN` on `openPipeline`. A pipeline without an `openPipeline` Lambda starts the state machine from `vamsExecute` itself, as `simulation/isaacLabTraining/lambda/vamsExecuteIsaacLabPipeline.py` does.

**Compliance output.** A pipeline that backs a compliance pipeline rule writes one `compliance-output.json` (`{"complianceOutput": true, "status": "success"|"error", "measurements": {...}, "errors": [], "pipelineMetadata": {}}`) under `outputS3AssetResultsPath`; the `measurements` keys are the `outputField` names of the rule's checks, and a written file replaces the derived `execution_success` / `processing_duration_seconds` measurements. The writer is `backendPipelines/common/compliance_output.py`, vendored like `manifestHelper.py`: copy it into the pipeline's own `lambda/` or `container/` directory and import `compliance_output`, since a deployed pipeline holds only that directory. Copies stay byte-identical to the canonical one (`backendPipelines/tests/test_compliance_output_helper.py`). A container pipeline forwards `outputS3AssetResultsPath` with the other output paths. Full rule in `backendPipelines/CLAUDE.md` "Compliance output"; author walkthrough in the user guide's "Building a pipeline for compliance checks".

### **Fitting a Diffusion Pipeline onto a Smaller Card**

Mirrors `backendPipelines/CLAUDE.md` "Fitting a Diffusion Pipeline onto a Smaller Card". `diffusers` memory controls are not equally safe, and they divide into two kinds:

-   **Controls that MOVE things.** `enable_model_cpu_offload` and `enable_sequential_cpu_offload` re-place modules between devices between steps. Behaviour-preserving for a stock pipeline, but a custom processor holding learned weights that the pipeline placed on the device ITSELF is not known to the offload hooks, and the forward pass then raises inside it. Installing the hooks succeeds, so the failure lands later and reads as a model fault.
-   **Controls that REPLACE things.** `enable_attention_slicing` ends in an unconditional `set_processor(...)` to a built-in `SlicedAttnProcessor`, with no preservation path. `set_use_memory_efficient_attention_xformers` replaces the processor too (it copies state only for Custom Diffusion processors).

**Attention slicing destroys a custom attention processor, and a model whose behaviour lives in one is ruined silently**: Image to 3D's Step1X-3D texture stage (`DecoupledMVRowColSelfAttnProcessor2_0`, loaded from `step1x-3d-ig2v.safetensors`) logged a clean success and wrote a plausible texture of the wrong subject. The rules:

1. **Before applying a memory control, look for a custom processor or adapter.** An `init_custom_adapter`, a `load_custom_adapter`, an IP-Adapter, a LoRA-in-processor, or any `set_attn_processor` call in the pipeline's own construction means attention slicing is off the table AND component offload is suspect. VAE slicing touches neither; on Image to 3D it was enough on its own for a 22 GiB card. **When two optimisations are applied together, neither has been tested.**
2. **A control that cannot fail is not evidence that it worked.** `enable_attention_slicing` succeeds when it destroys an adapter. Guard the behaviour with a test that the call is absent, not with a runtime check that cannot see the damage.
3. **A sweep that changes the symptom without fixing it is pointing above itself.** Read the code the pipeline actually runs, at the revision the image pins, before sweeping parameters.

### **Carrying Colour Across a Mesh Transformation**

Mirrors `backendPipelines/CLAUDE.md` "Carrying Colour Across a Mesh Transformation". A pipeline that changes a mesh's topology (decimation, a repair ladder, a reconstruction) gets geometry back and nothing else, so any colour has to be carried over. Every mistake below produces a model that looks wrong in the viewer and none fails a run:

1. **Ask what the quantity IS before choosing how to transfer it.** Colour is a continuous field over the surface; a **uv coordinate is not**, since it indexes a discontinuous chart layout. Never copy each new vertex the uv of its nearest old vertex: its triangles sweep across the atlas. Measured as mean colour error against the untransferred output: re-baking the atlas 7.9, per-vertex colour 10.9, copying uv values 43.4.
2. **Query the SURFACE, not the vertices.** The snapshot carries the original **faces**. Locate the closest point on the original surface, take its barycentric coordinates in that triangle, and read the field there, never at the nearest surviving vertex. **Inset the read toward the triangle's centre by a fraction of a texel**, because a decimation's surviving vertices sit on creases and chart borders.
3. **A colour palette is not a texture.** `trimesh`'s `ColorVisuals.to_texture` emits one texel per distinct colour (a lookup table), and a renderer samples per **fragment**, so most rendered pixels come out wrong; a flat-shaded preview hides it. Use the carrier each format reads: glTF carries a per-vertex colour array natively; Wavefront OBJ needs an image, so bake one (rasterise the colour into the charts an unwrap lays out and flood the gaps from the nearest written texel).
4. **Unwrap at unit scale, and measure the layout you get back.** xatlas works in absolute units with fixed epsilons and silently leaves a chart it cannot parameterise at (0, 0). `texturing._unwrap` normalises the geometry before calling xatlas, checks the fraction of vertices at the origin, retries with bounded charts, and the re-bake declines a layout that stays collapsed in favour of per-vertex colour. **Distrust a success line from a stage that cannot fail; log the number that would have been wrong.**
5. **A model's OWN atlas can be wrong for a renderer, and the fix is per model.** A contiguous preserved atlas ships intact with its gaps flooded; a densely chart-packed one is collapsed to per-vertex colour read from the mesh's own uv (each corner read a texel and a half inside its face and a vertex's corners averaged; an exactly-black sample is cleared background and left out; a vertex with no written sample takes the reading of the copies at its position). The decision is a property of the MODEL, `ModelAdapter.ATLAS_IS_CHART_PACKED` on the selected adapter: scope the collapse to the model measured to need it, never to every preserved atlas. A collapsed mesh's glTF export welds the per-vertex splits (mean colour of the copies) and recomputes smooth normals; a mesh that still carries an atlas keeps its uv seams split.
6. **Carry a per-face colour by its cell's index, not through VTK's own cell data.** `vtkTriangleFilter` returns more cell-data rows than cells on a mesh that also holds lines, vertices or strips, and makes fewer than n - 2 triangles of a polygon with a repeated corner; pyvista's `is_all_triangles` ignores strips. `geometry_budget._triangles_with_face_colours` (3D Thumbnail) reads the polygons' and strips' colours at their own offsets, keeps all-triangle polygons as they are, and triangulates the other polygons and the strips on their own with each cell's index as cell data, using it only when there is one index per triangle.

**Get ground truth by switching the transformation off** (for example `MESH_CLEANUP=false`) before changing the processing, and **render per fragment when judging texture placement**: a flat colour per face makes a broken parameterisation and a packed palette both look fine.

### **Running a Coding Agent as a Pipeline Stage**

Image to 3D's Blender agent path runs OpenAI's Codex CLI, reasoning with a vision model on Amazon Bedrock, against a headless Blender (`backendPipelines/genAi/imageTo3d/container/models/blenderagent.py`). The full rationale is in `backendPipelines/CLAUDE.md` "Running a Coding Agent as a Pipeline Stage"; the rules that generalise to any agent stage:

1. **Confinement is configuration, and each key is load-bearing.** Codex's `workspace-write` sandbox makes `/tmp` and `$TMPDIR` writable by default, so the workspace sits outside `/tmp` and `exclude_slash_tmp` / `exclude_tmpdir_env_var` are set. Commands get no network and no credentials. Test the configuration keys — a misconfigured sandbox does not fail, it widens.
2. **Completion is a set of files, never the final message.** The adapter checks for `output/model.glb` plus `DONE.json` and loads the mesh. The same holds at the other end: read the input the stage edits before the agent starts, and fail the run when it does not load. The GenAI CAD STEP agent's `read_input` in `genAi/cadStepAgent/container/cad_step_agent/run.py` ends a modify run whose input STEP file is not a solid part before any model call.
3. **Bridge the wire protocols locally on the task role.** Codex speaks only the Responses API; a loopback LiteLLM proxy calls Bedrock Converse with the default credential chain, so no API key exists. The prompt goes on stdin (`-`), because `--image` swallows a trailing positional prompt. `blenderagent_tools/bridge_image_hook.py` lifts images out of tool results, which the Bedrock OpenAI models refuse inside a tool result.
4. **The model id is deployment configuration, never a constant or a template field.** `models.blenderagent.bedrockModelId`: the commercial template ships `global.openai.gpt-6-astra`, the GovCloud and EU Sovereign templates ship it empty, and `getConfig()` requires it whenever the agent is enabled and rejects a `global.`/`us.` prefix outside `aws`. The construct passes it as `BLENDERAGENT_BEDROCK_MODEL_ID` and names it in the job role's `bedrock:InvokeModel` grant. The sandbox mode is fixed in the adapter. Test: `infra/test/config/configPartitionValidation.test.ts`.
5. **State the downstream acceptance criteria exactly, and give the agent a tool for any it cannot cheaply meet.** A softened criterion yields a model that looks right and fails the gate; fusing parts into one manifold body is a mandatory tool step (`bl_solidify.py`).
6. **The agent's checks must measure what the gate measures.** Count bodies, not watertight shells; print render and reference colours as a hex value and a word the agent must copy. Judge the output with something that is not the agent.
7. **Give the agent the judge, and the answers the input already holds.** `blenderagent_tools/agent_gate.py` runs the pipeline's print gate, shape descriptors and silhouette match inside the sandbox; `bl_silhouette_base.py` reads the front outline off the photograph.
8. **A model id the bridge library does not know gets no tools, silently.** `bridge_image_hook.ensure_model_known` registers the configured id with its nearest known sibling's capabilities. Symptom: a run that ends in seconds, exit 0, zero commands.
9. **Broker other models through files; do not open the sandbox.** `container/agent_broker.py` serves workspace request files with the task role, confines paths to the workspace and allows only listed operations.
10. **Hand an image model a picture, not an atlas, and composite its edit under the mask.** `blenderagent_tools/bl_view_fill.py` (arithmetic in bpy-free `view_fill.py`).
11. **Refuse a completed response that produced nothing.** Bedrock occasionally answers `ConverseStream` with HTTP 200 and zero output tokens; `bridge_image_hook.empty_completion` raises so Codex retries instead of ending its turn. Measure the fault in AWS CloudTrail, not the agent log.

The agent's notes and self-assessment go on the execution through `GenerationResult.diagnostics`, not the asset; renders and the transcript go to the auxiliary prefix.

### **Pipeline Best Practices**

#### **Pipeline Development Rules**

1. **Use Case Organization**: Group pipeline code by use case in `/backendPipelines/`
2. **Configuration Driven**: All pipelines must be configurable via `config.ts`
3. **VPC Awareness**: Distinguish between VPC-required and optional pipelines
4. **Container Separation**: Keep container code separate from Lambda orchestration
5. **Required Lambda Files (CRITICAL)**: Every pipeline `lambda/` directory MUST include `__init__.py`, `customLogging/__init__.py`, and `customLogging/logger.py`. Copy from any existing pipeline (e.g., `backendPipelines/3dRecon/splatToolbox/lambda/`). Without these, Lambda fails with `No module named 'customLogging'`. All `customLogging/logger.py` copies must stay byte-identical (verify with `find backendPipelines -path '*/lambda/customLogging/logger.py' -exec md5sum {} \; | awk '{print $1}' | sort -u`, which must print one hash): the logger redacts task tokens from every log line, so edit one copy, propagate to the rest in the same change, and add the new pipeline's path to `LOGGER_COPIES` in `backendPipelines/tests/test_pipeline_logger_identity.py` (the one list; `test_pipeline_logger_formatter.py` reads it too). Log an event as a structured field (`logger.info("Event", event=event)`), never as an f-string, and never log a task token on its own. The same byte-identity rule applies to every vendored `manifestHelper.py`. The 3dBasic Lambda-container pipeline logs through `lambdaContainer/common/logger.py` instead, and VAMS reads a Lambda step's log group only for lines that contain the workflow execution id: its handler puts the body's `workflowExecutionId` on every line with `logger.append_keys` after the task-token check and removes it with `remove_keys` first thing in each invocation, and a module that logs on the handler's behalf uses a Powertools child logger of the handler's service (`child=True`) so its lines carry the id too. trimesh decodes model text that is not UTF-8 only through `charset_normalizer`, which the 3D Basic Conversion image does not install, so that pipeline reads the text as UTF-8 first (`check_input_text` in `lambda.py`) and fails with a message saying the file could not be read (#910). The 3D Basic Conversion also checks the input size before downloading (`size_check.py`) and parses the model in a worker process without AWS credentials (`conversion_worker.py`), and installs its packages by hash (`pip install --require-hashes`). Full rule: `backendPipelines/CLAUDE.md` "Files a Model Input References" and "3D Basic Conversion image: how a model is read and written". The image also builds an AWS Batch target (one Dockerfile, two final targets, one shared `convert()` entry; the launcher Lambdas, with the usual `customLogging/` and `manifestHelper.py` copies, deploy with `useConversion3dBasic.batchTier.enabled`): `backendPipelines/CLAUDE.md` "3D Basic Conversion image: the AWS Batch tier".
6. **Error Handling**: Implement comprehensive error handling and logging
7. **Resource Cleanup**: Ensure proper cleanup of temporary resources
8. **VPC Builder Updates (CRITICAL)**: A pipeline whose compute is an AWS Batch, ECS, or Fargate job must be added to condition blocks in `infra/lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts` (the one that adds the private and public subnet groups is `vpcHasPrivateAndPublicSubnets()` in `infra/lib/helper/vpcSubnetLayout.ts`) — **which ones depends on the subnets its compute runs in.** Decide that first, by looking at what `pipelineBuilder-nestedStack.ts` passes as the pipeline's `pipelineSubnets`: `pipelineNetwork.isolatedSubnets.pipeline` or `pipelineNetwork.privateSubnets.pipeline`. Search for `useSplatToolbox` (private) and `usePreview3dThumbnail` (isolated) to see both treatments. A Lambda-only pipeline appears in no block: it has no container image to pull and no compute environment to place, and its functions join the VPC only under `useGlobalVpc.useForAllLambdas`. When a pipeline offers a container branch behind a sub-flag, key the block condition — and the `vpcRequiringFeatures` entry in `config.ts` — on **`enabled && <sub-flag>`**, never on the pipeline's `enabled` alone, or the pipeline forces a VPC on every deployment that enables it.

    - **Subnet creation** (~line 343): adds public + private subnets. **Private-subnet pipelines only** — `subnetPrivateConfig` is `PRIVATE_WITH_EGRESS` and the `ec2.Vpc` sets no `natGateways`, so listing an isolated-subnet pipeline here creates one NAT gateway per Availability Zone (~$66/month at two AZs) that nothing routes through. Omitting it for a private-subnet pipeline fails its compute environment with "Resource subnets are required".
    - **Pipeline-only endpoints** (~line 651): creates Batch, ECR API, ECR Docker endpoints in the isolated subnets. **Required for every pipeline, either placement** — without it Batch cannot pull the container image.
    - **ECS endpoint** (~line 736): the `needsEcsPrivate` variable. **Private-subnet pipelines only** — this is the ECS control-plane endpoint an EC2-launch-type container instance's agent needs; Fargate tasks do not use it. One ENI per AZ, ~$15/month.
    - **Service-endpoint gates**: only for a container that calls a service with no endpoint yet. The Bedrock Runtime endpoint condition is an OR of three named booleans declared above the Bedrock `if`: `bedrockFromAllLambdas = useForAllLambdas && ((useSystemGenAiMetadata.enabled && useGenAiAnalysis !== false) || vectorSearch.enabled)` (an attributes-only pipeline calls no Bedrock model), `bedrockFromSearch = vectorSearch.enabled && searchLambdasInVpc(config)` and `bedrockRuntimeFromContainer = useGenAiVideoSopBom.enabled`, which also creates `TranscribeEndpoint` (mirrors `infra/lib/nestedStacks/pipelines/CLAUDE.md` block 4).

    Which flags belong where is read from the source, and the two lists below are asserted against it by `infra/test/platform/steeringVectorSearchRelease.test.ts` (the block anchors are shared with `infra/test/security/vpcEndpointsAndAuthGrants.test.ts`):

    Isolated-subnet flags (block 2 only): `useConversion3dBasic.batchTier`, `useConversionCoordinateTransform`, `useCogConversion`, `useGenAiVideoSopBom`, `useMediaPreviews`, `usePreview3dThumbnail`, `usePreviewPcPotreeViewer`, `useSystemGenAiMetadata.useFargateRenderer`, `useZipDownloads`. The batchTier flag is keyed on the pipeline being enabled and batchTier.enabled together.

    Private-subnet flags (all three blocks): `useGenAiCadStepAgent.runtime`, `useImageTo3d`, `useModelOps`, `useNvidiaCosmos`, `useNvidiaCosmos3`, `useNvidiaFoundationFlow`, `useNvidiaGr00t`, `useRapidPipeline.useEcs`, `useRapidPipeline.useEks`, `useSplatToolbox`.

    The GenAI CAD STEP agent is keyed on `useGenAiCadStepAgent.runtime` because only its `fargate` runtime runs a Batch job; its `agentcore` runtime appears in no block. `useIsaacLabTraining` places its compute in private subnets (blocks 1 and 2) but takes the ECS endpoint through `needsEcsIsolated`, so it appears in neither list. The 3D Basic Conversion native CAD converter on its default GPU instances (`nvidiaCadConverter.enabled` without `cpuOnlyWithLicense`, EC2 launch type in the isolated subnets) takes the ECS endpoint through `needsEcsForCadGpu` and adds the ECS Agent and ECS Telemetry endpoints, so it is in neither list; `infra/test/vpc/nvidiaCadGpuEcsEndpoints.test.ts` covers both modes. `useConversion3dBasic` (with `batchTier` off) and `useSystemGenAiMetadata.enabled` are Lambda-only and appear in no block; the SYSTEM GenAI metadata pipeline's Amazon Bedrock Runtime endpoint is keyed on `useForAllLambdas` and `vectorSearch.enabled`, not on the renderer sub-flag. A container that calls a service with no interface endpoint yet also gets a service-endpoint gate beside the Bedrock Runtime `if` (block 4): the Bedrock Runtime endpoint is created when `bedrockFromAllLambdas` (`useForAllLambdas` with the SYSTEM GenAI metadata pipeline or vector search), `bedrockFromSearch` (vector search with the search Lambdas in the VPC) or `bedrockRuntimeFromContainer` (`useGenAiVideoSopBom.enabled`) holds, and the Transcribe endpoint when `bedrockRuntimeFromContainer` holds. Regression coverage: `infra/test/pipelines/coordinateTransformVpcPlacement.test.ts` asserts both directions — no NAT for an isolated-subnet pipeline, NAT present for a private-subnet one — and `infra/test/pipelines/videoSopBomVpcPlacement.test.ts` asserts that block 4's container gate creates `.transcribe` and `.bedrock-runtime` without `useForAllLambdas`. `infra/test/security/vpcEndpointsAndAuthGrants.test.ts` asserts each flag's block membership from its `privateSubnetBatchFlags` / `isolatedSubnetBatchFlags` lists — add a new pipeline's flag to the matching list.

    **Placement also decides how the pipeline treats an asset bucket in another Region.** The manifest names every input file's `bucketRegion` and the output bucket's; `vamsExecute` passes `inputBucketRegion` / `outputBucketRegion` to `openPipeline`, `constructPipeline` writes the definition's `bucketRegions` map, and the container signs each bucket's requests for its Region. The NVIDIA containers that run the AWS CLI rather than boto3 (Cosmos 3, Predict v2.5, Reason, Transfer, GR00T) carry the registry in their `manifest_io.py` (`register_bucket_regions`, `bucket_region`, `s3_region_args`) and spread `manifest_io.s3_region_args(uri)` into every `aws s3` / `aws s3api` command that addresses an asset bucket (`backendPipelines/genAi/nvidia/tests/test_container_s3_region_routing.py` compares the five copies); FoundationFlow's container carries the same registry in its own `manifest_io.py`, held to it by `backendPipelines/genAi/nvidia/foundationflow/container/tests/test_s3_region_routing.py`. An isolated-subnet pipeline additionally calls `manifestHelper.enforce_inputs_in_region(resolved)` right after `enforce_single_input_file` (a multi-file pipeline such as Video SOP/BOM calls it right after the manifest resolves, before its own count and HeadObject gates): its compute reaches Amazon S3 in the deployment Region and in the Regions the VPC builder created a cross-Region S3 interface endpoint for (`app.useGlobalVpc.addCrossRegionS3Endpoints`), so its lambda builder sets `CROSS_REGION_S3_ENDPOINT_REGIONS` on the `vamsExecute` function from `Config.crossRegionS3EndpointRegions(config)` — the helper the VPC builder iterates — and the gate rejects any other Region before the job is submitted. `infra/test/pipelines/isolatedPipelinesCrossRegionEndpointEnv.test.ts` holds the env value to the endpoint list. A pipeline that hands `s3://` locations to a third-party container image (ModelOps, RapidPipeline ECS/EKS) is same-Region only and calls `manifestHelper.enforce_same_region_io(resolved)` there instead, rejecting a cross-Region input or output bucket. `backendPipelines/tests/test_pipeline_cross_region_inputs.py` requires every `vamsExecute*.py` to be in exactly one class (isolated-subnet gate, Region-consuming, same-Region-only). Full rule: `backendPipelines/CLAUDE.md` step 2.

    **The pipeline reads its input at the launch version.** `vamsExecute` forwards `resolved['inputVersionId']` (the first manifest input file's `versionId`, `""` when there is none), `openPipeline` puts it on the state machine input, `constructPipeline` on the definition (only when there is one) or, for an image that parses its definition into plain dataclasses, in a second Batch command element `{"inputVersions": {<stage type>: <version id>}}` that the new image's `__main__` applies (`apply_input_versions`) and an image built before the field never reads, so a run reaching an old image mid-upgrade still starts (another launch value for such an image, such as 3dThumbnail's results folder `outputResults`, goes in that same element, which then always carries `inputVersions`, `{}` without a version, because an image built since the field refuses the element without it), and the container passes it as `VersionId` on every read of the input file — `aws s3api get-object --version-id` for an AWS CLI container — sending exactly today's call when it is `""`. A deleted version fails the run naming file and version. A third-party image that reads Amazon S3 itself and cannot take a version (ModelOps) is pointed at a copy: when the launch version is no longer current, `constructPipeline` copies it to `pipelines/modelops.staged-inputs/<pipelineId>/<executionId>/<original key>` in the auxiliary bucket and names the copy in the handler's input and in `stagedInputS3Uri`. `pipelineEnd` deletes every version of the copy on success and on failure (the ECS task's `ResultPath` keeps that field in the state), and the bucket's lifecycle rule for the prefix (`Config.MODELOPS_STAGED_INPUT_PREFIX`) expires a copy a crashed run leaves. A current-version or no-version run reads the original object and makes no extra call, except a single-file asset's object (`inputAssetRootS3Key` without a trailing `/`, equal to the input key, in the input's bucket: `single_file_asset_object`), which is always read from that copy, so the folder the image is given holds that file only and not the other keys of the object's own folder. The image therefore reads none of the file's companion files from a copy (`documentation/docusaurus-site/docs/pipelines/model-ops.md` says so). A state machine that maps an explicit payload into `constructPipeline` (RapidPipeline EKS) maps `inputVersionId` too, defaulting it to `""` first so an execution input without it does not fail the step. S3 authorizes a versioned read as `s3:GetObjectVersion`, so a container, job or pod role built from statements over `getS3AssetBucketRecords()` grants it beside `s3:GetObject` (`infra/test/pipelines/pipelineInputVersionGrants.test.ts`); a Lambda granted through `grantReadPermissionsToAllAssetBuckets` already has it. `backendPipelines/tests/test_pipeline_input_versions.py` checks the chain repo-wide. Full rule: `backendPipelines/CLAUDE.md` "Input Version Threading".

9. **Batch Instance User Data (CRITICAL)**: A GPU pipeline's instance start-up script is a template string carrying CDK tokens (EFS file system id, bucket name, region). Three rules make it run, and each failure is silent — the deploy succeeds, the job succeeds, only the run time is wrong. All three were live in six pipelines at once. Test: `infra/test/launchTemplateUserDataTokens.test.ts`.

    - **Encode with `cdk.Fn.base64(userData)`**, never `Buffer.from(userData).toString("base64")`. Encoding during synth freezes each token as its debug text, so the template reads `mount -t efs -o tls ${Token[TOKEN.6935]}:/ ...`. Bash reads `${Token[...]}` as an array subscript, reports `syntax error: invalid arithmetic operator`, and **aborts the whole `scripts-user` module** — every later line is skipped too.
    - **Pin the compute environment to `launchTemplate.attrLatestVersionNumber`**, never `"$Latest"`. Batch merges the launch template with its own bootstrap into a Batch-managed copy (`Batch-lt-<hash>`) when the compute environment is created or updated. `"$Latest"` never changes, so a new template version is not a change to the compute environment and Batch keeps handing instances the stale merge — a correct fix can deploy, verify clean in the template, and reach no instance. Confirm a change by decoding the user data of the template the INSTANCE booted (`aws:ec2launchtemplate:id`), not the one the compute environment names. An L2 `ec2.LaunchTemplate` on an L2 `batch.ManagedEc2EcsComputeEnvironment` (Isaac Lab training) renders no version: pin it with `addPropertyOverride("ComputeResources.LaunchTemplate.Version", launchTemplate.latestVersionNumber)` on the environment's `CfnComputeEnvironment`, an in-place update because the L2 environment names no service role, uses `BEST_FIT_PROGRESSIVE` and renders `replaceComputeEnvironment: false`.
    - **Do not name a `serviceRole`.** Omitting it uses the Batch service-linked role (`AWSServiceRoleForBatch`), created on demand for a managed environment, and it is what makes the pin above deliverable: Batch permits `launchTemplate`, `instanceTypes`, `subnets`, `securityGroupIds`, `ec2Configuration` and `instanceRole` to be updated **"only for ... Compute Environment having a Batch Service Linked Role"**. With a named role the only delivery path is replacement, which fails on an environment carrying an explicit `computeEnvironmentName`, re-points job queues, and leaves `INVALID` environments behind. All three CloudFormation conditions are required for an in-place update: no `ServiceRole`, `BEST_FIT_PROGRESSIVE`, and `replaceComputeEnvironment: false`. AWS maintains the service-linked role's permissions as Batch gains features; a hand-rolled role does not track them.
    - **An existing environment cannot be migrated to the service-linked role, only replaced.** Batch rejects it: `A CE using a user-provided role cannot be updated to use Batch Service Linked Role`. Removing `ServiceRole` from the template is a silent no-op on a live environment — CloudFormation sends `UpdateComputeEnvironment` with no `serviceRole` and Batch reads that as "no change" (measured: CloudFormation recorded none while all seven GPU environments still reported their named role). Omit it anyway: every NEW environment gets the service-linked role, and an existing one adopts it the next time it is replaced for another reason.
    - **`replaceComputeEnvironment: false` ships with a CONSTRUCT ID change, in the same release.** The property forbids replacement, which is the one thing an environment still naming a service role needs (it can be neither updated in place nor migrated), so shipping it alone fails a v2.5 upgrade — measured: it rolled back nine pipeline stacks, twice. Changing the construct id makes the upgrade a CREATE plus DELETE rather than an update, so the property has no say in it and the new environment is born on the service-linked role with in-place updates enabled. One `cdk deploy`, no operator flags. Never express this migration as a property change on the existing resource.
    - **One command per line.** A trailing backslash in a template literal is a JavaScript line continuation, removed before the string exists, so the shell never sees it; written `\n` it becomes a real newline and splits the command.
    - **Leave evidence**: `mountpoint -q` rather than an assumed mount, a marker inside the mount, the log copied to a bucket, and the serial console (`ec2:GetConsoleOutput`) as the channel that needs no agent, no CLI, and no egress. Have the container compare the mount's **filesystem type** (`nfs`/`nfs4` vs `xfs`), since a host bind mount is indistinguishable from an empty local directory from inside a job.

10. **Model Weight Caching on a Shared Filesystem (CRITICAL)**: Six GPU pipelines cache HuggingFace weights on EFS with an Amazon S3 backup, each through its own divergent copy of `model_manager.py`. All three defects below were live in every copy; none fails a run, so they read as a slow model. Full detail in `backendPipelines/CLAUDE.md` "Caching Model Weights on a Shared Filesystem".

    - **Key the cache directory by what the cache is FOR, in step with the S3 prefix.** All four Cosmos pipelines mount one filesystem at one path and set the same `HF_CACHE_BASE`, while each restores from a different S3 prefix — and the check only asks "any weights here?". The first pipeline to run populates the directory and every other one reads a false hit, skips its restore, and downloads its own weights during inference. **This lay dormant while the EFS mount was broken** (an unmounted path is an empty local directory, so the check was correctly a miss); fixing the mount activates it. The cache directory therefore ends in the pipeline segment of its own `S3_HF_CACHE_PREFIX`, so the two cannot drift apart; Image to 3D keys its cache per model (`hf_cache/{model_key}`), which is the pattern to follow. Clearing a shared cache is a deployment decision, never a run setting: a run that cleared it would pull weights from under the runs reading it. Image to 3D's `modelCacheGeneration` moves every model to a new directory and prefix (`hf_cache/g{N}/{model_key}`) instead, so nothing is deleted under a running job. Weights a library keeps outside the HuggingFace layout belong under the same directory: Image to 3D points rembg's `U2NET_HOME` at `hf_cache/{model_key}/rembg`, fetches the selected session's ONNX file in the cache stage (`fetch_rembg_session`, seeded from the image's baked copy for the default session, retried like `fetch_repo`) and declares it through `ensure_models_cached(..., required_files=...)`, so the S3 backup carries it and a cache holding the model's weights but not the session's is a miss. Each backend names its session explicitly rather than taking the library default, so the file fetched is the file read.
    - **Ask whether THIS RUN's weights are cached, and stop at the first file.** `list(hub_dir.rglob(f"*{ext}"))` walks the whole tree per extension to test emptiness — 477 s of a 606-second run on a network filesystem, against 0.0 s for a per-repository early-exit check. A snapshot directory exists as soon as a download starts, so its presence proves nothing; look for `.safetensors`, `.bin`, `.pth` or `.ckpt` inside it, and for `.pt` where the repository ships its checkpoints that way, as Cosmos Transfer's does. The repository name is also what distinguishes one model VARIANT from another (2B from 14B, Nano from Super) where they share a cache directory, so the caller passes the run's own repository via `ensure_models_cached(..., repos=(...))`. Naming only the primary repository is sufficient, because the S3 backup is written after a successful run; a name that is wrong or unknown degrades to a restore, never to a hit on the wrong weights. The per-repository check is byte-identical across every pipeline's copy — edit one, propagate to all; `backendPipelines/genAi/nvidia/tests/test_model_cache_check.py` asserts it has not diverged.
    - **Verify the cache path is a network filesystem and log which.** A host bind mount is indistinguishable from an empty local directory from inside a job. Discriminate by filesystem TYPE from `/proc/mounts` (`nfs`/`nfs4` vs `xfs`), never by the presence of a mount point — a bind mount appears there regardless, so that check passes always. A check that cannot fail is worse than no check.

11. **Per-partition identifiers must not be inherited**: default a model, endpoint or entitlement-scoped identifier only in the partition where it is known to exist, and require it elsewhere. `app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId` is the worked example: which Bedrock foundation models an account may invoke differs by partition **and** account entitlement, and the value is both the `modelId` passed to the Converse API and the model named in the Lambda's `bedrock:InvokeModel` resource ARN — so a commercial default gives a GovCloud or EU Sovereign deployment that synthesizes and deploys cleanly then fails at first invoke. The EU Sovereign template ships it blank with `useGenAiAnalysis` off and the GovCloud template names a `us-gov.` inference profile; `getConfig()` requires it whenever the GenAI layer is on. `validateSystemGenAiModelId()` checks every model id of the block (`analysisModelId`, `textModelId`, `embeddingModelId`): it rejects an ARN, an id outside `BEDROCK_MODEL_ID_PATTERN`, and an inference-profile prefix outside the partitions `BEDROCK_INFERENCE_PROFILE_PREFIXES` lists for it (add a new geographic prefix there, or its grant names a model that does not exist). Test: `infra/test/bedrockModelPartition.test.ts`. The commercial default of `app.pipelines.useGenAiCadStepAgent.bedrockModelId` is `GENAI_DEFAULT_BEDROCK_MODEL_ID` in `config.ts`, which the commercial template, `config.json` and the ConfigBuilder preset repeat; it names a model whose Amazon Bedrock lifecycle status is `ACTIVE`, because Bedrock refuses a `LEGACY` model to an account that has not called it for 30 days while its inference profile still lists as `ACTIVE`. Test: `infra/test/config/genAiDefaultBedrockModel.test.ts`. The Image to 3D Blender agent's `models.blenderagent.bedrockModelId` is stricter: the commercial template carries `global.openai.gpt-6-astra`, `getConfig()` requires it whenever the agent is enabled in any partition and rejects an inference-profile prefix its partition does not offer (`validateBedrockProfilePrefix()`, shared by every GenAI pipeline's model-id check; every grant removes the prefix with `BEDROCK_INFERENCE_PROFILE_PREFIX`, and `infra/test/config/bedrockProfilePrefixSingleTable.test.ts` fails on any other prefix list), and `useStabilityImageEditing` (which grants `us.` inference profiles) defaults to, and is accepted only in, the commercial partition's US Regions. Test: `infra/test/config/configPartitionValidation.test.ts`. Related: build DNS names from `cdk.Aws.URL_SUFFIX` rather than a literal `amazonaws.com` (the EFS mount-target name in a GPU pipeline's user data needs `amazonaws.eu` in EU Sovereign), take service principals from `Service("...").Principal` rather than a literal `ec2.amazonaws.com`, and never fall back to a literal region such as `us-east-1` — `AWS_REGION` is always set in Lambda and Batch, so a fallback can only point somewhere that does not exist in a sovereign partition.

12. **A directory containing `.synced-commit` is overwritten from upstream on every `cdk synth` — and on every `cdk list`.** `SplatToolboxConstruct.syncContainerSources` clones the pinned commit and copies every upstream file over `backendPipelines/3dRecon/splatToolbox/container/`. An edit to one of those files survives until the next CDK invocation and is then gone, with `git status` clean afterwards because the restored copy matches `HEAD`.

    `.gitignore` does **not** identify them — it lists only `Dockerfile`, `/src/*`, `LOCAL_DEBUG_README.md` and `.synced-commit`, so a tracked file such as `build_models_tar.py` looks VAMS-owned and is not. The observable proxy is the mtime: after a sync, upstream's files carry the marker's timestamp while VAMS additions (`__main__.py`, `vams_utils/`, `vams_bake_models.py`) keep their own. To change behaviour in an upstream-owned file, use a **programmatic injection** after the copy — the pattern the sync already applies to the Dockerfile — anchored on a pattern that throws when the anchor is missing.

13. **Adaptive Retry Configuration on Every Client**: every `boto3.client(...)` and `boto3.resource(...)` in `backendPipelines/` takes `config=Config(retries={'max_attempts': 5, 'mode': 'adaptive'})`. A pipeline Lambda or container calls Step Functions, Amazon S3, and EventBridge for the length of a job — hours on the GPU pipelines — so a bare client sits on botocore's default retry mode with no client-side rate limiting, and a sustained burst surfaces as a throttling error rather than being smoothed.

    Declare the constant **above the first client**, not merely after the imports: a few modules interleave imports with executable code (`multi/rapidPipelineEKS/lambda/consolidated_handler.py` builds a client and then keeps importing), and a constant placed after the last import lands below the client that uses it — `NameError` at module import, which in a Lambda is a cold-start 500 on every request. A deliberate departure (a non-idempotent call a retry would duplicate) needs a comment saying why, because the ratchet cannot tell it from an oversight. Coverage: `backend/tests/common/workflows/test_pipeline_boto_clients_configured.py`.

14. **Sub-Process and Log Registration**: `openPipeline.py` (or `executeBatchJob.py` when that lambda submits the job itself) registers the state-machine log entry with `sourceType`/`label`, the `subExecution` with `label`, and one container entry per Batch state (only the state the run is routed to when several states share one job definition) naming the group that job definition writes to — the pipeline's vended `/aws/vendedlogs/Pipelines/<Name><hash>` group for a Fargate job, `/aws/batch/job` for a GPU job with no log configuration — (`logStreamPrefix` `"<jobDefinitionName>/default/"`, `stageName` = the ASL state name, declared as a module-level `*_STATE_NAME` literal). The builder supplies `ORCHESTRATION_BUS_NAME` + `orchestrationBus.grantPutEventsTo(fun)`, `STATE_MACHINE_LOG_GROUP_NAME` / `_ARN`, `...vendedBatchJobLogGroupEnvironment(logGroup)` (Fargate) or `...batchJobLogGroupEnvironment()` (GPU) and the job-definition-name env the producer reads (`BATCH_JOB_DEFINITION_NAME`). Add the construct to `infra/test/pipelines/batchLogRegistrationEnv{Fargate,Gpu}.test.ts` (or `containerLogRegistrationEnvEcs.test.ts` for an ECS task) and assert the emitted entries in `lambda/tests/test_manifest_refactor.py`. Without it, abort leaves the compute running and the execution shows no stages or container logs. See "Registering Sub-Processes and Logs" above.

15. **Non-Root Containers Normalize Read Bits After COPY**: a container that drops to a non-root `USER` runs `RUN chmod -R a+rX <path>` on the line immediately after every `COPY` of source it reads. `COPY` preserves the build host's umask, so a hardened host (umask `077`/`027`) yields root-owned `600`/`640` files that raise `PermissionError: [Errno 13]` at import under the non-root user — invisible to the build, failing only at container runtime. `COPY --chown` alone is not sufficient. See "Read Bits on COPY'd Source in a Non-Root Container" above. Before `USER` it also gives that user every folder it writes at run time, including the working directory of each subprocess it starts; a working directory holding root-owned upstream sources gets the user's group and mode `1775` instead of a `chown` (see "Write Ownership in a Non-Root Container", #1312).

16. **CodeBuild Build Triggers Use the Shared Handler**: every `*CodeBuild-construct.ts` gives its build-trigger function `code: codeBuildTriggerCode()` (`infra/lib/nestedStacks/pipelines/constructs/codeBuildTrigger.ts`), which inlines the single handler `constructs/codeBuildTrigger/index.py`. The handler returns its data, retries `start_build` on throttling and transient errors, and raises otherwise so `cr.Provider` reports `FAILED`; a Delete never raises. Never paste a handler that calls `cfnresponse.send(...)` — behind the provider framework that reports to nothing, and a caught exception then deploys as a success. A construct whose consumer validates the image at create (the CAD STEP agent's AgentCore Runtime) keeps the shared handler as its provider's `onEventHandler` and adds an `isCompleteHandler` that waits on the returned `Data.BuildId`. The IAM4 suppressions on the trigger and the provider go through `addIamNagSuppressions` (roles only) and are scoped to `NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY`, followed by `NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC` for the VPC access policy (`infra/lib/helper/security.ts`). Coverage: `infra/test/pipelines/codeBuildTriggerHandler.test.ts`, `backendPipelines/tests/test_codebuild_build_trigger_handler.py`, `infra/test/pipelines/codeBuildTriggerSynthNag.test.ts`.

17. **A Feature Tracks Its Own Workflow Runs; Core Never Names a Pipeline** (mirrors `backendPipelines/CLAUDE.md` "Adding a New Processing Pipeline" and `infra/CLAUDE.md`): A feature that runs a workflow tracks it by storing the `workflowExecutionId` on its own record and reading the run status from the existing execution tracking (execution rows, read-time reconcile, the status-change rule) when its own record is read; it does not register a callback with the workflow core. Core workflow code never names or calls a specific pipeline. Clean up a feature's leftover artefacts with S3 lifecycle rules (e.g. abort incomplete multipart uploads) rather than a terminal hook. A system run's trigger value is the feature's own `System-<Identifier>` string (format checked by `systemPipelines.is_system_trigger`), never a value added to a core list; `backend/tests/handlers/workflows/test_system_pipeline_hooks.py` fails when `lambdaBuilder/workflowFunctions.ts` or the backend workflow core names a feature-specific trigger.
18. **Python dependencies are uv projects, audited in CI.** Every directory the build pip-installs from (a pipeline container, a pipeline Lambda layer, a Lambda whose code ships its own requirements) has a `pyproject.toml` (`requires-python` at the image or runtime Python, `[tool.uv]` with `package = false`, the repository's `required-version`, `exclude-newer = "7 days"` (the per-image Image to 3D locks under `genAi/imageTo3d/container/locks/` use an absolute date instead, the baseline build date, because their constraints pin every package and a relative window rejects baseline versions younger than it; moving the date earlier or to "7 days" fails `uv lock --check`, and `locks/tools/relock.md` has the step to move it), `environments = ["sys_platform == 'linux'"]`), a `uv.lock`, and the committed `requirements.txt` export the Dockerfile or layer bundling installs with pip (see `backend/CLAUDE.md` "Updating Python Dependencies (uv-Managed)"). The `python-dependency-audit` CI job finds the new lock by itself and must stay green. A GPU image's project may narrow `environments` to the image's machine, as Cosmos Transfer's and Isaac Lab training's do with `platform_machine == 'x86_64'`, so its export carries only the wheels the image installs; the Isaac Lab training image's export is `requirements.lock`, the name its Dockerfile installs. `infra/test/ci/pythonDependencyLocks.test.ts` fails a pyproject or requirements file with no `uv.lock` beside it unless `.github/python-lock-exemptions.json` lists it with a `reason` and `plannedIn`. GPU images whose requirement sets are not yet locked (the shared Image to 3D `requirements.txt`, which one of its seven images (SAM 3D) still installs, and Splat Toolbox) are listed there with the change that will lock them; the Image to 3D Stable3DGen, TripoSR, Step1X-3D, Hunyuan3D-2, TRELLIS.2 and Blender agent images are locked per image (see "Pinning a Container's Dependencies"); Cosmos Transfer's NCCL wheel, the Isaac Lab training image's lock and the GR00T image's two locks are locked. The GR00T project (`genAi/nvidia/gr00t/containerN1.7`, GR00T N1.7, Python 3.12) is a uv project of the same shape: `pyproject.toml` copies Isaac-GR00T `main`'s `dependencies` at the Dockerfile's `STABLE_COMMIT` (N1.7 has no `base` extra), `upstream-requirements.json` records them with the x86_64 flash-attn wheel of its `[tool.uv.sources]`, and its `check_upstream_requirements.py` (tomllib, the image's system Python 3.12) compares both after the clone; `override-dependencies` move torch/torchvision to the 2.9 patch release, diffusers, msgpack and GitPython to fixed releases, and leave out TensorRT, DeepSpeed and `datasets` with the never-matching marker, each with its reason. Its Dockerfile installs `requirements-build.lock` with uv, then `requirements.lock` with the virtual environment's pip and `--extra-index-url` for the PyTorch CUDA 12.8 index, because that index also serves CUDA builds of other packages (`torchcodec 0.8.0+cu128`) which `==0.8.0` matches and only pip keeps to the files whose hash the lock holds; `pip check` runs before Isaac-GR00T itself is installed `--no-deps`. The build then imports `launch_finetune` and `open_loop_eval` and runs `n1_7_profile.check_against_clone`, so a lock that leaves out a needed package, or an embodiment tag or modality configuration file VAMS names that upstream moved, fails the build. Its `ownRequirements` suite setting keeps the GPU lock off the CPU runner. The audit pins the prebuilt flash-attn wheel URL as `name==version` for pip-audit (A requirement in an export that points at a URL (`name @ <URL>`) is accepted only as a wheel whose file name is the package's and whose URL starts with an allowed prefix in `pin_direct_urls` (today the flash-attn release assets used by the GR00T image); the audit then checks it as `name==<version>` with the version read from the file name, and any other direct URL (a git source, an archive, another host) fails the run. Only `ALLOWED_DIRECT_URL_PREFIXES` in `.github/scripts/python_dependency_audit.py` decides which URL is accepted, and after the prefix the URL must be one `v<tag>/<file>.whl` with no dot segment, percent-encoding, query or fragment.) A jest test (`pipelineImageLocks.test.ts`) holds the Dockerfile's `STABLE_COMMIT`, the record's commit and the commit line of `pyproject.toml` equal, and the record equal to the first lines of `pyproject.toml`. To move `STABLE_COMMIT`: copy the new commit's list into `upstream-requirements.json` and the first lines of `pyproject.toml`, update the commit (and the wheel, if upstream moved it) in both, run `uv lock`, and re-export both locks. (mirrors `backendPipelines/CLAUDE.md` "Adding a New Processing Pipeline" item 22)

#### **A Batch GPU Compute Environment's Instance Types Must Be Able to Run Its Job**

AWS Batch accepts a compute environment whose instance types cannot hold the job and then leaves the job `RUNNABLE` with no error, so the check is made at synthesis. Three precedents in `infra/config/config.ts`: the Cosmos 3 tiers (`validateInstanceTypeGpuCount()`, against `GPU_COUNT_BY_INSTANCE_TYPE`, plus `validateCosmos3EdgeInstanceTypeSize()` for the one-GPU Edge job's `COSMOS3_EDGE_JOB_*` vCPUs and memory), Isaac Lab (`validateIsaacLabInstanceTypes()`, against `ISAAC_LAB_CAPABLE_INSTANCE_SPECS` and the `ISAAC_LAB_JOB_*` constants that the job definition also reads), and NVIDIA FoundationFlow (`validateFoundationFlowConfig()`, against `ISAAC_LAB_CAPABLE_INSTANCE_SPECS` with the `FOUNDATIONFLOW_JOB_*` constants that its job definition also reads). Each type must offer the job's vCPUs, GPUs and **registered** memory (`estimatedRegisteredMemoryMiB()`: the ECS agent registers about 97% of installed memory less 32 MiB, so a 32 GiB type never holds a 32,768 MiB job). A type the tables do not know is a warning, a known-too-small type is an error. Set `useOptimalInstanceClasses: false` on a GPU-only environment, or the CDK adds the CPU-only `optimal` class. Size a warm floor (`minvCpus`) from the job, not from one instance type's name. A new accelerated size goes into both tables and into `documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts`, which mirrors them by hand. Tests: `infra/test/pipelines/isaacLabInstancePool.test.ts`, `infra/test/pipelines/cosmos3InstanceTypeGpuCount.test.ts`, `infra/test/pipelines/cosmos3EdgeAndReasoning.test.ts`, `infra/test/config/foundationFlowConfig.test.ts`.

**A deprecated configuration key warns at synthesis, then is retired.** In its deprecation release the key keeps deploying; `getConfig()` writes a `Configuration Warning:` and the nested stack that builds it adds one `Annotations.of(this).addWarningV2(...)` per enabled key, both from one list in `config.ts` that names the replacement (the Cosmos 2.x keys: `COSMOS2_DEPRECATED_MODEL_KEYS`, `enabledDeprecatedCosmos2Keys()`, `cosmos2DeprecationMessage()`; mirrored in ConfigBuilder `validation.ts` as `cosmos2-deprecated-*` warnings). The list's gates mirror what the stack builds, so a warning appears exactly for a deployed key. The retirement release then fails `getConfig()` for an enabled key (the v2.7.0 GenAI metadata retirement is the model).

GR00T fine-tuning has one model, `app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B` (GR00T N1.7), a `GPU_INSTANCE_TYPE_LISTS` tier sized for G6e. With the pipeline enabled it must be enabled, name a non-empty `instanceTypes` and a `maxVCpus` above 0, and name no type in `GR00T_N1_7_UNSUITED_GPU_FAMILIES` (an error: older than Ampere or under 40 GB). `getConfig()` backfills a missing `gr00tN1_7_3B` block as off. GR00T N1.5 (`gr00tN1_5_3B`) was removed in v2.8.0: right after the retired-pipeline-key loop, `getConfig()` throws `GR00T_N1_5_REMOVED_ERROR` when `useNvidiaGr00t.enabled` and the N1.5 block's `enabled` are both exactly `true`, and otherwise deletes the raw `gr00tN1_5_3B` key (`RETIRED_GR00T_MODEL_KEY`) before anything reads it, so a v2.7 `config.json` that carries it disabled deploys as it is; the ConfigBuilder mirrors the refusal as `gr00t-n1-5-removed`. Tests: `infra/test/pipelines/gr00tN17Models.test.ts`.

Claude Code counterpart: `infra/CLAUDE.md`, "A Batch GPU Compute Environment's Instance Types Must Be Able to Run Its Job".

#### **Pipeline Configuration Rules**

1. **Enable/Disable Flags**: Every pipeline must have an `enabled` boolean flag
2. **Validation Required**: Add configuration validation in `getConfig()`
3. **Environment Specific**: Support different configurations per environment
4. **Container URIs**: External container pipelines must specify ECR URIs
5. **Resource Limits**: Define timeout, memory, and other resource limits

#### **Pipeline Security Rules**

1. **Least Privilege**: Grant only necessary permissions to pipeline functions
2. **VPC Isolation**: Use isolated subnets for pipeline processing
3. **Encryption**: Use KMS encryption for all pipeline data
4. **Network Security**: Use dedicated security groups for pipeline resources
5. **Container Security**: Scan container images for vulnerabilities

### **OpenSearch Serverless Connectivity**

A **private** OpenSearch Serverless collection (`app.openSearch.useServerless.allowPublic = false`) is reached only through a VPC endpoint, and the endpoint **type is selected by the collection generation** because the two generations expose different endpoint hostnames:

-   **NEXTGEN** (`nextGen = true`): hostname `{collection-id}.aoss.{region}.on.aws`, reached through a **standard EC2 interface endpoint** (`ec2.InterfaceVpcEndpoint`, service `com.amazonaws.{region}.aoss-data`, `privateDnsEnabled: true`), built via `new ec2.InterfaceVpcEndpointAwsService("aoss-data", "com.amazonaws", 443)`.
-   **CLASSIC** (`nextGen = false`): hostname `{collection-id}.{region}.aoss.amazonaws.com`, reached through the OpenSearch Serverless-managed endpoint (`opensearchserverless.CfnVpcEndpoint`), which provisions its own Route 53 private hosted zone.

The chosen endpoint's id populates the network policy `SourceVPCEs`. Of the stock Lambdas, only the OpenSearch-facing ones (search, fileIndexer, assetIndexer, crOsReindexer, and the schema-deploy custom resource) and — when `app.vectorSearch.enabled` — the four vector Lambdas (`vectorIndexer`, `vectorReindexer`, `systemWorkflowLauncher`, `vectorSearchService`, built by `lib/lambdaBuilder/osVectorSearchFunctions.ts`) run in the VPC — `useForAllLambdas` is not required for a private collection; an add-on whose Lambdas reach a resource inside the VPC places them there the same way, with its feature in `getConfig()`'s VPC-requiring features (`addonVpcRequiringFeatures()` in `config/addon/addonConfig.ts`). The vector Lambdas take the same placement decision as the search Lambdas through `lib/helper/searchPlacement.ts::searchLambdasInVpc` (provisioned OpenSearch, a private Serverless collection, or `useForAllLambdas`), so a private collection also puts them in the VPC and the Amazon Bedrock Runtime interface endpoint is created alongside. The schema-deploy custom resource Lambda uses a long timeout (14 min) and a readiness poll because a freshly created collection/endpoint, plus a NEXTGEN scale-to-zero cold start (10–30s), can take minutes to become reachable. Backend Lambdas sign with SigV4 service name `aoss` when `OPENSEARCH_TYPE=serverless`.

**`addVpcEndpoints` gating (NEXTGEN only).** The NEXTGEN endpoint is a standard EC2 interface endpoint, so it follows `useGlobalVpc.addVpcEndpoints` like every other interface endpoint. The construct computes `createEndpointResources = useVPCEndpoint && (!nextGen || addVpcEndpoints)`:

-   When true, VAMS creates the endpoint, its security group, and the VPC network access policy, and runs the schema-deploy function in the VPC.
-   When false (private NEXTGEN + `addVpcEndpoints = false`, the **deferred** case), VAMS skips the endpoint **and** the network policy. The schema-deploy function runs **outside** the VPC, writes the SSM parameters, and skips index creation (the `DeploySSMIndexSchema` custom resource passes `deferIndexCreation: "true"`). The operator creates the `aoss-data` endpoint and a matching network policy manually. To then create the index mappings, set `app.openSearch.useServerless.deployDeferredIndexSchema = true` for one deployment (also overridable via CDK context); the construct computes `deferIndexCreation = deferVpcSetup && !deployDeferredIndexSchema` and runs schema-deploy in the VPC against the operator endpoint. Then reindex. The flag is ignored when `addVpcEndpoints = true`. CLASSIC's managed endpoint is not an EC2 interface endpoint, so it is not governed by `addVpcEndpoints` and is always created for a private collection. See `documentation/docusaurus-site/docs/developer/opensearch.md`.

## 🔧 **Lambda Builder and Constructs Patterns**

### **Lambda Builder Pattern**

The VAMS project uses a sophisticated lambda builder pattern to organize Lambda functions by domain. Each domain has its own builder file in `infra/lib/lambdaBuilder/` that contains multiple related Lambda functions with consistent patterns for permissions, environment variables, and configuration.

#### **Lambda Builder Architecture**

```
infra/lib/lambdaBuilder/
├── assetFunctions.ts         # Asset management functions
├── authFunctions.ts          # Authentication functions
├── databaseFunctions.ts      # Database management functions
├── metadataFunctions.ts      # Metadata operations
├── pipelineFunctions.ts      # Pipeline execution functions
├── workflowFunctions.ts      # Workflow management functions
└── [domain]Functions.ts      # Domain-specific function groups
```

#### **Lambda Builder Function Pattern**

```typescript
// ✅ CORRECT - Lambda builder function pattern
export function build[FunctionName]Function(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "[functionName]";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.[domain].${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,

        // VPC Configuration Pattern. A Lambda that exists to reach a resource inside the VPC (the
        // OpenSearch-facing builders, an add-on's in-VPC builders) ORs its own feature flag into this
        // condition, and its feature is listed in getConfig()'s vpcRequiringFeatures (an add-on's
        // through addonVpcRequiringFeatures()), so useGlobalVpc.enabled=false fails synth
        vpc: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? vpc : undefined,
        vpcSubnets: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? { subnets: subnets } : undefined,

        // Environment Variables Pattern
        environment: {
            // Handler-specific env vars only (resource names resolved from SSM)
            PRESIGNED_URL_TIMEOUT_SECONDS: config.app.authProvider.presignedUrlTimeoutSeconds.toString(),
        },
    });

    // Permissions Pattern - DynamoDB
    storageResources.dynamo.assetStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.databaseStorageTable.grantReadData(fun);
    // SSM resource name parameters grant via globalLambdaEnvironmentsAndPermissions

    // Permissions Pattern - S3
    grantReadWritePermissionsToAllAssetBuckets(fun, "read"); // "readWrite" only for a writer of asset locations
    storageResources.s3.assetAuxiliaryBucket.grantReadWrite(fun);

    // Permissions Pattern - KMS
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);

    // Global Permissions and Environment
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);  // Injects VAMS_RESOURCE_PARAM_PREFIX + SSM grant

    // CDK Nag Suppressions
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    return fun;
}
```

#### **Permission Helper Functions**

```typescript
// ✅ CORRECT - Use permission helper functions from security.ts

// Grant read permissions to all asset buckets
grantReadPermissionsToAllAssetBuckets(lambdaFunction);

// Grant read/write permissions to all asset buckets. The access argument is required and decides the
// run-time bucket access tags (app.assetBuckets.runtimeRegistration.enabled): "read" for a function that
// writes only the default bucket's run area (pipelines), "readWrite" only for one that writes asset
// locations (uploads, file operations, the large object copy, bucket sync, the output step)
grantReadWritePermissionsToAllAssetBuckets(lambdaFunction, "readWrite");

// Every direct asset-bucket statement (a policy naming record.bucket, a record.bucket.grant* loop, a
// container job role's input policy) tags its role beside it; ECS execution roles, deploy-time roles and
// roles that use only the default bucket's run area do not. test/security/runtimeBucketAccessTags.test.ts
// pins the read set, the write set and the exempt roles.
tagRuntimeBucketAccess(role, "read");
// An add-on that needs a narrower grant on run-time buckets than the two core tags (#3315) lists a
// contribution in infra/common/addonRuntimeBucketAccess.ts (RUNTIME_BUCKET_ADDON_CONTRIBUTIONS, empty on
// development) and tags its roles beside its own grants; core names no add-on.
tagRuntimeBucketAddonAccess(role, "vams:assetBucketsExample", "write");

// Grant explicit catalog access to the same-Region asset buckets, in one of three modes:
// "queryRead" (current objects), "subscriberRead" (reads and version listing) and "catalogWrite"
// (reads, version listing, bucket checks, and writes and version deletes at any key under the registration's base prefix with a .vams-catalog/ folder segment; the handlers confine them to each asset's own catalog folder).
// A bucket in another Region is never named.
grantCatalogAccessToAllAssetBuckets(fn, "subscriberRead", config.env.region);

// Grant access to external asset bucket customer managed KMS keys (no-op when
// no external bucket declares a bucketKmsKeyArn). The grant*AssetBuckets helpers
// above already call this; call it directly for locally-built container/Batch/
// ECS/EKS/Step Functions roles that read or write asset buckets.
grantExternalAssetBucketKmsKeys(roleOrFunction);

// Add KMS permissions for encryption/decryption
kmsKeyLambdaPermissionAddToResourcePolicy(lambdaFunction, storageResources.encryption.kmsKey);

// Add global environment variables and permissions
globalLambdaEnvironmentsAndPermissions(lambdaFunction, config);

// Suppress CDK Nag errors for S3 permissions
suppressCdkNagErrorsByGrantReadWrite(scope);
```

#### **Lambda Function Dependencies Pattern**

```typescript
// ✅ CORRECT - Lambda function dependencies
export function buildAssetServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    sendEmailFunction: lambda.Function, // Dependency on another Lambda
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = new lambda.Function(scope, "assetService", {
        // ... function configuration
        environment: {
            // Reference other Lambda functions
            SEND_EMAIL_FUNCTION_NAME: sendEmailFunction.functionName,
            // ... other environment variables
        },
    });

    // Grant invoke permissions to dependent functions
    sendEmailFunction.grantInvoke(fun);

    return fun;
}
```

### **Constructs Pattern**

VAMS uses CDK constructs to encapsulate reusable infrastructure patterns. Constructs provide a higher-level abstraction for complex AWS resources.

#### **Construct Structure Pattern**

```typescript
// ✅ CORRECT - Construct interface pattern
export interface [ConstructName]Props extends cdk.StackProps {
    readonly config: Config.Config;
    readonly storageResources?: storageResources;
    readonly customProperty?: string;
}

// ✅ CORRECT - Construct implementation pattern
export class [ConstructName]Construct extends Construct {
    public readonly [outputResource]: [ResourceType];

    constructor(parent: Construct, name: string, props: [ConstructName]Props) {
        super(parent, name);

        // Merge with default properties
        const mergedProps = { ...defaultProps, ...props };

        // Create resources
        this.[outputResource] = this.createResources(mergedProps);

        // Add CDK Nag suppressions if needed
        this.addNagSuppressions();
    }

    private createResources(props: [ConstructName]Props): [ResourceType] {
        // Resource creation logic
        return resource;
    }

    private addNagSuppressions(): void {
        // Add justified suppressions
        NagSuppressions.addResourceSuppressions(
            this.[outputResource],
            [
                {
                    id: "AwsSolutions-[RuleId]",
                    reason: "Detailed justification for why this suppression is needed in the VAMS context.",
                },
            ],
            true
        );
    }
}
```

#### **WAF Construct Example**

The Web ACL rules come from `config/policy/wafPolicyConfig.json` (loaded into `config.wafPolicyJSON` in `getConfig()` and passed through `cf-waf-stack.ts` as `props.wafPolicy`). Rule precedence is `props.rules` (explicit) > `buildRulesFromPolicy(props.wafPolicy)` (config-driven) > `legacyDefaultRules` (count-only Common Rule Set when no policy is supplied).

```typescript
// ✅ CORRECT - Real VAMS construct example
export interface WafPolicyConfig {
    managedRuleGroups?: Array<{
        name: string;
        vendorName: string;
        managedRuleGroupName: string;
        priority: number;
        block?: boolean; // true => group's own block actions apply; false => count-only
        // Per-rule overrides within the group: set one rule to count/allow/block without
        // disabling the group. The shipped policy counts ten Common Rule Set rules that
        // match ordinary VAMS requests (the two size rules for upload bodies / presigned-URL
        // query strings, plus SizeRestrictions_URIPATH, RestrictedExtensions_URIPATH /
        // _QUERYARGUMENTS and GenericLFI_URIPATH / _QUERYARGUMENTS / _BODY, which fire on the
        // asset file keys VAMS carries in paths, query strings and bodies, and
        // GenericRFI_QUERYARGUMENTS / _BODY, which fire on URLs in metadata and search values).
        ruleActionOverrides?: Array<{ name: string; action: "count" | "block" | "allow" }>;
    }>;
    rateBasedRules?: Array<{
        name: string;
        priority: number;
        limit: number; // per 5-min window per aggregate key
        aggregateKeyType?: string; // accepted for compatibility; every rule is emitted with "IP"
        forwardedIPConfig?: { headerName?: string; fallbackBehavior?: string }; // accepted, not emitted
        blockResponseCode?: number; // default 429 (throttle), with a JSON custom-response body + Retry-After (exposed cross-origin); no CORS allow headers
    }>;
}

function buildRulesFromPolicy(policy: WafPolicyConfig): Array<wafv2.CfnWebACL.RuleProperty> {
    const rules: Array<wafv2.CfnWebACL.RuleProperty> = [];
    for (const group of policy.managedRuleGroups || []) {
        const ruleActionOverrides = (group.ruleActionOverrides || []).map((o) => ({
            name: o.name,
            actionToUse:
                o.action === "count"
                    ? { count: {} }
                    : o.action === "allow"
                    ? { allow: {} }
                    : { block: {} },
        }));
        rules.push({
            name: group.name,
            priority: group.priority,
            overrideAction: group.block === false ? { count: {} } : { none: {} },
            statement: {
                managedRuleGroupStatement: {
                    vendorName: group.vendorName,
                    name: group.managedRuleGroupName,
                    ...(ruleActionOverrides.length ? { ruleActionOverrides } : {}),
                },
            },
            visibilityConfig: {
                sampledRequestsEnabled: true,
                cloudWatchMetricsEnabled: true,
                metricName: group.name,
            },
        });
    }
    // ... rateBasedRules omitted for brevity
    return rules;
}

export class Wafv2BasicConstruct extends Construct {
    public webacl: wafv2.CfnWebACL;

    constructor(parent: Construct, name: string, props: Wafv2BasicConstructProps) {
        super(parent, name);
        props = { ...defaultProps, ...props };
        const wafScopeString = props.wafScope!.toString();

        // Precedence: explicit props.rules > policy config > legacy default.
        const resolvedRules =
            props.rules ||
            (props.wafPolicy ? buildRulesFromPolicy(props.wafPolicy) : legacyDefaultRules);

        const webacl = new wafv2.CfnWebACL(this, "webacl", {
            description: "Basic WAF",
            defaultAction: { allow: {} },
            rules: resolvedRules,
            scope: wafScopeString,
            visibilityConfig: {
                cloudWatchMetricsEnabled: true,
                metricName: "WAFACLGlobal",
                sampledRequestsEnabled: true,
            },
        });

        this.webacl = webacl;
    }
}
```

The shipped `wafPolicyConfig.json` overrides ten Common Rule Set rules to `count`; every other Common Rule Set rule and the whole Known Bad Inputs and Amazon IP Reputation List groups keep blocking. VAMS carries asset file keys URL-encoded in the URI path (`.../download/stream/{proxy+}`, `.../auxiliaryPreviewAssets/stream/{proxy+}`), in query strings (`listFiles`, `fileInfo`) and in JSON bodies (move/copy/upload/download), and the backend validates every key, so these rules fire on legitimate requests without adding protection. `SizeRestrictions_BODY` is the only Common Rule Set rule that blocks purely on body size (>8 KB), so counting it lets multi-part upload bodies up to the API Gateway REST 10 MB payload cap pass. `SizeRestrictions_QUERYSTRING` blocks query strings over 2048 bytes, and the SuperSplat viewer loads a file by passing a presigned Amazon S3 URL in a `?load=` parameter — double-encoded to survive the viewer's two decode passes — so the iframe request for the static viewer page exceeds it. `SizeRestrictions_URIPATH` blocks URI paths over 1024 bytes, which an encoded key in a deep folder tree exceeds on the stream routes. `RestrictedExtensions_URIPATH` / `RestrictedExtensions_QUERYARGUMENTS` block file names ending `.log`, `.ini`, `.cfg`, `.conf`, `.config`, …; the backend upload blocklist `UNALLOWED_FILE_EXTENSION_LIST` (`backend/backend/common/constants.py`) admits these, so a blocked read path leaves a file that uploads but never views or downloads, and VAMS executes nothing it serves from S3. `GenericLFI_URIPATH` / `GenericLFI_QUERYARGUMENTS` / `GenericLFI_BODY` block any encoded `../`; every backend path validator rejects `..` segments (`backend/backend/common/validators.py`) and keys resolve against S3 object keys, not a local filesystem. `GenericRFI_QUERYARGUMENTS` / `GenericRFI_BODY` block a URL that names an IPv4 address (`http://10.0.0.1/x`) in query arguments or a body; metadata values, search text and pipeline parameters carry such URLs as data, and the backend never fetches or includes a resource a request names. `count` (never `allow`) keeps a matching request flowing through the rate rule and recorded in CloudWatch metrics and the WAF log. The override set is pinned exactly by `infra/test/waf/wafCommonRuleSetOverrides.test.ts` — widening or narrowing it is a deliberate edit of both the policy and that test.

The shipped `VAMS-RateLimit` rate-based rule is built with `aggregateKeyType: IP`, the address AWS WAF observes on the connection, for both the CloudFront-scoped and regional web ACLs. A `FORWARDED_IP` key is accepted in the policy file but not emitted, and the construct raises a synth warning naming the rule when one is set: a header-derived address is supplied by the caller, so it can be rotated to evade the limit, and AWS WAF omits a request that carries no such header from the rule's evaluation entirely — which is every direct `execute-api` caller. The `fallbackBehavior` covers only a malformed address in a header that is present, not a missing header. The limit is set well above a single active user's request rate (VAMS polls execution status, does multi-part uploads, and streams large viewer files). Rate blocks return `429` (`blockResponseCode`, default 429) with a shared `CustomResponseBody` (`VamsRateLimitBody`) registered on the ACL — distinct from the `403` used for auth denials, so the web `apiClient` and the VAMS CLI treat it as a retryable throttle (honor `Retry-After`) rather than an auth failure. The custom response carries static `responseHeaders` (`WAF_RATE_LIMIT_RESPONSE_HEADERS` in the construct): `Retry-After: 1` and `Access-Control-Expose-Headers: Retry-After`, and nothing else. The REGIONAL ACL is associated with the REST API stage, and API Gateway renders a WAF block — custom response included — through its `WAF_FILTERED` gateway response (`gatewayResponseDefinitions` in `rest-api-gateway-construct.ts`), which keeps the rule's `429` and adds `Access-Control-Allow-Origin` and `Access-Control-Allow-Headers`. The web app calls the stage cross-origin in every topology — it sends its API requests to the base URL `/api/amplify-config` returns (the execute-api invoke URL, or the API custom domain) — so those headers are what let a browser read the 429, and the WAF response must not repeat the CORS allow headers: API Gateway appends WAF's copy to its own and the browser rejects `Access-Control-Allow-Origin: *, *` outright. `Access-Control-Allow-Methods` is likewise left off — it matters only on a preflight, and a throttled `OPTIONS` is answered by WAF before the API's MOCK integration, so it can never be a successful preflight. What API Gateway does not add is `Retry-After`, which the web `apiClient` sleeps on before its single retry, and `Access-Control-Expose-Headers`, without which a cross-origin caller cannot read it (`Retry-After` is not CORS-safelisted). Header values are literal strings (WAF expands no variables) and `Content-Type` must not be listed (WAF sets it from the body's `contentType`). Managed-group blocks carry no custom body or headers of their own (a group-level `overrideAction` cannot carry a custom response, and a per-rule `block.customResponse` override for every rule in every group is not maintained). A managed-group block at the API stage is answered by the `WAF_FILTERED` gateway response (a `403` naming the web ACL and the request ID); on CloudFront and the ALB it keeps the WAF default 403. On a CloudFront deployment the REGIONAL ACL (only; the construct throws for the CLOUDFRONT scope) receives `originVerifySecretArn`: every rate-based rule gets the scope-down `NOT (OR (header x-vams-origin-verify == current, == current))`, two EXACTLY byte matches resolving the secret's `current` (a rotation sets them to new and previous in the live ACL; a later stack update resolves both to `current`), so CloudFront-forwarded requests are rate-limited only by the CLOUDFRONT ACL (viewer address) and direct execute-api and custom-domain requests by the regional one; its logging configuration redacts the header beside `authorization`. The 429, its body and headers and the `IP` key are unchanged. Unit tests: `infra/test/waf/wafRateLimit.test.ts` (rule, body, the exact two headers, a guard that the three CORS allow headers stay absent, and the scope-down), `infra/test/waf/wafCommonRuleSetOverrides.test.ts` (override set), `infra/test/waf/wafLogging.test.ts` (redaction).

An add-on whose legitimate requests trip a managed rule contributes **scoped rule exclusions** through `infra/lib/nestedStacks/addon/addonWafExclusions.ts` (`addonWafRuleExclusions(config)`, which joins the exclusions each enabled add-on builds in its own module under `infra/lib/nestedStacks/addon/<addon>/` and returns none when no enabled add-on needs one), which `buildWafStacks()` in `infra/lib/cf-waf-stack.ts` passes to both web ACLs. Each exclusion (`WafScopedRuleExclusion`) sets the named managed rules to `count` and adds a re-block rule named `reapplyRuleName`, evaluated after every other rule in the ACL, that blocks on their labels unless both the URI path as received, which API Gateway routes on, and its URL-decoded, path-normalized form are at or below one of the `uriPathPrefixes` of an exclusion that relaxes that label: equal to the prefix (a trailing slash is ignored) or starting with it and a `/`, so `/api/x` does not cover `/api/xy`. Two exclusions relaxing the same rule therefore exempt its label on the prefixes of both, and each re-block rule holds one clause per set of prefixes that exempts its labels. A prefix is matched against the path the stage receives, which begins with `/${API_GATEWAY_STAGE_NAME}`, and costs about 48 WCU in each web ACL (an EXACTLY and a STARTS_WITH match in each form, 10 per text transformation), a label 1. The regional ACL is the one on the REST API stage, so it evaluates every request that reaches the stage on the path the stage receives, whether the request was made to the invoke URL or the API custom domain or was forwarded by CloudFront. The CloudFront ACL evaluates a request to `<distribution>/api/*` first, on the viewer's path, which CloudFront forwards to the stage with no origin path, so the same prefixes match there; without the exclusions it would block an exempted request before the regional ACL saw it. The ALB, which shares the regional ACL, only redirects API paths (test: `infra/test/waf/wafScopedRuleExclusions.test.ts`, with a fixture exclusion). In a block-mode group, a relaxed rule the policy overrides to `count` or `allow` keeps that action and is not re-blocked, one it overrides to `block` is relaxed and re-blocked like any other, and each exclusion's labels are deduplicated before the re-block rule is built. Synth fails (`validateScopedRuleExclusions()`) for a `reapplyRuleName` that is not a valid AWS WAF rule and metric name, repeats another exclusion's or names a policy rule; an exclusion relaxing no rule; a label other than the rule's documented label in `AWS_MANAGED_RULE_LABELS` (copied verbatim from the AWS WAF Developer Guide pages it cites, compared exactly, letter case included); a rule or group missing from that table (add the documented label there); and a prefix that is empty, covers the whole API or does not start with `/${API_GATEWAY_STAGE_NAME}/`. An exclusion's optional `unrelaxedRules` names the rules it does not relax that still match its requests; `warnUnrelaxedRules` raises a synth warning `VAMS:WafPolicy:<reapplyRuleName>:unrelaxed:<group>[:<rule>]` for each one the policy enforces (a named rule in a block-mode group that the policy does not count or allow, or a whole group in block mode). A scoped exclusion may carry `routes` instead of `uriPathPrefixes`, not both. A route is a `WafRouteShape`: an HTTP method and the whole path as segments starting with the stage name, where a wildcard segment stands for one non-empty path parameter. `routeExemption` compiles a shape to a method byte match plus an anchored regex match on the path as received and again after `URL_DECODE` then `NORMALIZE_PATH`, both required, so an encoded slash, a dot segment, a doubled or trailing slash, a letter-case change, a sibling prefix and another method are re-blocked, and a request matching no shape stays blocked. `validateRouteShapes()` fails synth for an invalid method, fewer than three segments, a first segment other than the stage name, a segment that is neither a wildcard nor a literal of letters, digits, hyphen and underscore, a wildcard right after the stage name or last, a repeated shape, and prefixes mixed with routes. A route adds a method match and two regex matches to the re-block rule, so confirm the web ACL capacity with `CheckCapacity` after adding one. Rule name, metric name and priority are unchanged, the shipped policy renders byte-identical, and `uriPathPrefixes` exclusions render as before (`test/waf/wafRouteShapeExclusions.test.ts`). An add-on's steering names its exclusions and the tests that pin them. `infra/test/waf/wafTopology.test.ts` asserts every web ACL association, where each web ACL ARN goes and the fronting premises in full synths.

#### **Seeded Default Metadata Schemas**

`apiLambda/constructs/dynamodb-metadataschema-defaults-construct.ts` seeds the four GLOBAL default schemas (`app.metadataSchema.autoLoadDefault*`) with conditional `putItem` calls: create writes a default unless an edited row exists, update refreshes a row only while it exists and its `modifiedBy` is still `SYSTEM_USER` (or `SYSTEM`, matched read-only for rows the 2.4.0 to 2.5.3 seeds wrote), and both ignore `ConditionalCheckFailedException`. The items carry no synth-time timestamp. A release changes a shipped default only by adding optional fields, never by renaming, retyping or removing one, and its CHANGELOG entry names the schema ID and the field, because a deployment never rewrites a default a user has edited. Test: `infra/test/platform/metadataSchemaDefaultsSeed.test.ts`.

**Reserved system identity.** The auth, compliance and metadata-schema seeds write `SYSTEM_USER` from `SYSTEM_USER_ID` in `common/systemIdentity.ts`, the mirror of `SYSTEM_USER_ID` in `backend/backend/common/constants.py` (held equal by `test/platform/systemIdentity.test.ts`). Import it; do not repeat the literal. The seeded user-role row of an existing deployment keeps working with no migration: the backend refuses the id as a sign-in or API-key identity, not as a stored row.

A fifth GLOBAL default, `fileMetadata` (ID `default-file-metadata-schema`), comes from the deployment-time file `infra/config/metadataSchema/defaultFileMetadataSchema.json` (shape of a schema create request: `schemaName`, optional `fileKeyTypeRestriction`, `fields`), read by `loadDefaultFileMetadataSchema()` in the same construct and seeded with the same `seedCalls()` conditions. It ships with `fields: []` and has no config flag: the file's content is the switch. A missing, blank or `{}` file, or one with empty or absent `fields`, seeds nothing (no custom resource); a present file that the metadata schema API would refuse (bad JSON, unknown key, field rules from `backend/backend/models/metadataSchema.py`, duplicate names, more than 500 fields or 200 KB serialized) fails the synth naming the file. `geopoint`/`geojson` default values are refused in the file. Keep its rules in step with that model: the file may refuse more than the API, never less, and `infra/test/platform/fixtures/defaultMetadataValueCrossCheck.json` is checked against both sides (backend test `backend/tests/models/test_metadataSchema_default_value_crosscheck.py`). Its seed has a fixed logical id (no `schemaIndex`). Emptying the file later leaves an already seeded row. Test: `infra/test/platform/defaultFileMetadataSchemaSeed.test.ts`.

Every deploy-time seed `AwsCustomResource` (the auth defaults, the system and admin users, the metadata schema defaults and the feature-switch rows) sets `serviceTimeout: SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT` (`infra/lib/helper/seedCustomResource.ts`, 10 minutes, above the provider function's own timeout), so a response CloudFormation does not register fails the stack operation within minutes instead of after its one-hour default. A new seed sets it too. Test: `infra/test/platform/seedCustomResourceServiceTimeout.test.ts`.

**Operational alarms.** An alarm a stack adds on a dead-letter queue or a function metric is built with `queueBacklogAlarm` or `functionMetricAlarm` (`infra/lib/helper/operationalAlarms.ts`, mirrors `infra/CLAUDE.md`). They give it the DLQ form (5-minute `Maximum`, above 0, one period, missing data not breaching), a name carrying the deployment (`${config.name}-${config.app.baseStackName}-<suffix>`), and no alarm action, since VAMS has no notification topic and operators attach their own. The alarms that predate the helper build the same form inline: the bucket-sync rejected-queue alarm (`bucketSyncRejectedQueueAlarm` in `nestedStacks/storage/storageBuilder-nestedStack.ts`, on a queue that holds events bucket sync could not attribute to one asset, not on a dead-letter queue), the bucket-sync created and deleted DLQ alarms in the same file, the search indexer DLQ alarms (`nestedStacks/searchAndIndexing/searchBuilder-nestedStack.ts`), the vector indexing DLQ alarms (`nestedStacks/searchAndIndexing/constructs/vectorIndexing-construct.ts`) and the large object copy reconcile DLQ alarm (`lambdaBuilder/assetFunctions.ts`). `LargeObjectCopyExecutionsFailedAlarm` (`lambdaBuilder/assetFunctions.ts`) uses a 5-minute `Sum` of failed executions, so it is not in the DLQ form. Test: `infra/test/platform/operationalAlarms.test.ts`.

**Core modules without an add-on lane.** A new core module that an add-on calls but that has no add-on counterpart (a shared helper) is added to `CORE_FILES_WITHOUT_ADDON_LANE` in `infra/test/addon/addonCoreSeparation.test.ts`, which fails on any add-on name in it.

### **Security Helper Integration**

#### **What the Security Helpers Do**

-   **`kmsKeyLambdaPermissionAddToResourcePolicy`**: Grants KMS Decrypt/Encrypt/GenerateDataKey/ReEncrypt/ListKeys/CreateGrant/ListAliases on the VAMS KMS key
-   **`setupSecurityAndLoggingEnvironmentAndPermissions`**: Grants read on auth/constraints/userRoles/roles tables. Grants CloudWatch PutLogEvents on all 9 audit log groups. **No longer injects table or log group environment variables** (non-pipeline handlers resolve these from SSM).
-   **`globalLambdaEnvironmentsAndPermissions`**: Adds `VAMS_RESOURCE_PARAM_PREFIX` env var (SSM parameter prefix for resource name resolution) and grants ssm:GetParameter, ssm:GetParameters, ssm:GetParametersByPath on the deployment's resource-name parameter prefix, and ssm:GetParameters alone on the sibling chunk path `<prefix>Chunks/*`.
-   **`isCognitoMfaCheckEnabled`** (used by the authorizer builder only): computes whether the API Gateway authorizer can reach Cognito for the MFA-preference check (Cognito enabled and the authorizer running **outside** the VPC — `FALSE` when Lambdas run in the VPC via `useForAllLambdas`, regardless of partition, because VAMS creates no Cognito VPC interface endpoints). Sets `COGNITO_AUTH_ENABLED` on the **authorizer Lambda only**; the authorizer resolves MFA status via `AdminGetUser` and passes `vams:mfaEnabled` to handlers through the authorizer context, so handler Lambdas need no Cognito access. **Cognito with `useForAllLambdas` needs a route to Amazon Cognito that the admin provides.** The setting is allowed (owner, 2026-11-29; the real fix is #916), but the authorizer inside the VPC must also download Amazon Cognito's public signing keys (the JWKS), so without a NAT gateway or another egress path from the VPC to Amazon Cognito every authenticated call returns `500`. VAMS creates no such path, and no VAMS-created VPC layout provides one; an imported VPC with a NAT route does. The deployment guide and the configuration reference say so.
-   **`suppressCdkNagLambda`**: Applies the standard per-Lambda IAM4/IAM5 suppressions (AWSLambdaBasicExecutionRole, AWSLambdaVPCAccessExecutionRole, wildcard KMS actions) on the function's role and policies, instead of the whole stack
-   **`suppressCdkNagErrorsByGrantReadWrite`**: Suppresses AwsSolutions-IAM5 for S3 and resource wildcards, on the IAM policies under the scope
-   **`addIamNagSuppressions`**: Adds IAM4/IAM5 suppressions to the IAM resources under a scope that each rule reads (roles for IAM4; policies, and roles with inline policies, for IAM5) instead of `NagSuppressions.addResourceSuppressions(scope, ..., true)`, which copies them onto every resource (#1647). Throws on any other rule id
-   **`suppressCdkNagLambdaFrameworkResources`**: Called once on the core stack. Applies the same IAM4/IAM5 suppressions only to CDK-generated framework roles (custom-resource providers, bucket deployments, `AwsCustomResource`) and VAMS custom-resource roles that the per-function helper cannot reach

**IAM inline policy budget** (mirrors `infra/CLAUDE.md`): IAM refuses a role whose inline policies exceed 10,240 characters, and deployed sizes grow with the stack name, the partition and Region names, a customer managed key and an enabled execution type, so a role that fits in a commercial synth can fail a GovCloud deploy. CDK's own overflow split moves what does not fit into generated `OverflowPolicy<n>` managed policies by its size estimate; `cdk.json` sets `@aws-cdk/aws-iam.arnSizeEstimate` to 280 (CDK's default 150 is below real table ARNs of about 200) so that split keeps every role's inline total under the budget in every partition (#1499). Every role in `apiBuilder` and `apiBuilder2` stays at or under 9,216 (90%) in the commercial, CMK, GovCloud, EU Sovereign and worst-case cells (`infra/test/security/iamInlinePolicyBudget.test.ts`, estimator `infra/test/support/iamPolicySize.ts`; a role already above it is a named, shrink-only exception). On a large role, write DynamoDB grants as exact statements (each table once, only the actions the handler calls, only the indexes it queries), pinned by a backend test that records the handler's calls and a synth test of the same list; and split routes needing grants the rest do not onto their own function: the execution service handler runs as `executionService` (lists, abort, re-run), `executionDetails` (details and its pages), `executionLogs` (logs) and `executionPermanentDelete` (permanent delete), with `EXECUTION_SERVICE_ROUTES` selecting the routes each function serves. The workflow-lock statements of the lock handlers (the execution service and the execution details function among them) stay in a role-inline `ExecutionLockPolicy` (`attachExecutionLockPolicy`) of their own and never in a role's default or overflow policy: CDK splits only the default policy, and CloudFormation updates the default and overflow policies separately during a deploy, so a lock call could be refused mid-deploy. `workflowExecutionLockGrants.test.ts` pins it in every shipped template, the customer-managed-key cell and the worst-case cell (owner decision 2026-11-14).

**No customer managed policies of our own** (mirrors `infra/CLAUDE.md`, #1499): never `iam.ManagedPolicy`, nor `addManagedPolicy()` / `managedPolicies:` with a stack-created policy; grant inline, with resource-based policies, or with AWS managed policies. CDK's generated overflow policy is the one kind allowed, and each one on an API role stays at or under 5,530 (`infra/test/security/noCustomerManagedPolicies.test.ts`).

**CDK Nag suppression scope.** No suppression in any file under `infra/lib` may carry a regex that matches every `Resource::` finding; `test/security/nagSuppressionScope.test.ts` walks every file that declares suppression regexes. Write one entry per wildcard shape, anchored to the partition, account and Region, with its own reason; a bare `Resource::*` goes through `suppressCdkNagUnscopableResourceWildcard(fun, reason)` on the one function that needs it. The execution functions reach pipeline sub-state-machines (CDK-generated names) with account-wide `states:` grants, and `batch:TerminateJob` is on `job/*` of this account and Region (job ids carry no deployment prefix). State machines VAMS deploys with CDK carry the `vams:stackname` tag (the core stack name); the ones the workflow service creates at run time (`stepfunctions_builder.create_state_machine`) do not today, and pipelines deployed outside VAMS should add it. A future version may restrict the stop grant to tagged state machines and would tag the run-time state machines at creation first.

**Workflow service internal-action invoke** (mirrors `infra/CLAUDE.md`): `grantWorkflowServiceInternalInvoke` (`lambdaBuilder/workflowFunctions.ts`) gives `pipelineService` and `executeWorkflow`, the callers of the workflow service's internal redeploy actions, `lambda:InvokeFunction` on the workflow service's exact `functionArn` in an explicit `PolicyStatement` (env `WORKFLOW_SERVICE_V2_FUNCTION_NAME`). It is written out instead of `grantInvoke()`, which adds `{functionArn}:*`, because the internal actions have no API Gateway authorizer: this grant and the handler's `SYSTEM_USER` cross-call check are their whole boundary. Neither caller gets a Step Functions or `iam:PassRole` grant. The workflow service's own `iam:PassRole` names only `workflowRole.roleArn` with `iam:PassedToService` = `Service("STATES").PrincipalString`. `test/security/workflowLambdaGrants.test.ts` pins both. Other Lambda-to-Lambda grants use `grantInvoke()`, as in the examples in this guide.

**Workflow execution status change rule** (mirrors `infra/CLAUDE.md`): `buildWorkflowStatusChangeRule` (`lambdaBuilder/workflowFunctions.ts`, "Workflow execution status change rule" section) is a default-bus rule on Step Functions `Execution Status Change` events with a terminal status and `stateMachineArn` prefix `IAMArn("vams-").statemachine` (never an account-wide match), targeting the execution service function with a KMS-aware DLQ. No new role or IAM statement; the Lambda permission is scoped to the rule ARN. Pinned by `test/workflows/workflowStatusEvents.test.ts`.

#### **KMS Key Permissions Pattern**

```typescript
// ✅ CORRECT - KMS key permissions for Lambda functions
export function kmsKeyLambdaPermissionAddToResourcePolicy(
    lambdaFunction: lambda.IFunction,
    kmsKey?: kms.IKey
) {
    if (kmsKey) {
        lambdaFunction.addToRolePolicy(kmsKeyPolicyStatementGenerator(kmsKey));
    }
}

// ✅ CORRECT - KMS policy statement generation
export function kmsKeyPolicyStatementGenerator(kmsKey?: kms.IKey): iam.PolicyStatement {
    return new iam.PolicyStatement({
        actions: [
            "kms:Decrypt",
            "kms:DescribeKey",
            "kms:Encrypt",
            "kms:GenerateDataKey*",
            "kms:ReEncrypt*",
            "kms:ListKeys",
            "kms:CreateGrant",
            "kms:ListAliases",
        ],
        effect: iam.Effect.ALLOW,
        resources: [kmsKey.keyArn],
    });
}
```

#### **S3 Bucket Security Pattern**

```typescript
// ✅ CORRECT - S3 bucket security policies
export function requireTLSAndAdditionalPolicyAddToResourcePolicy(
    bucket: s3.IBucket,
    config: Config.Config
) {
    // Require TLS for all S3 operations
    bucket.addToResourcePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.DENY,
            principals: [new iam.AnyPrincipal()],
            actions: ["s3:*"],
            resources: [`${bucket.bucketArn}/*`, bucket.bucketArn],
            conditions: {
                Bool: { "aws:SecureTransport": "false" },
            },
        })
    );

    // Add additional custom policies from configuration
    if (config.s3AdditionalBucketPolicyJSON) {
        const policyStatementJSON = config.s3AdditionalBucketPolicyJSON;
        policyStatementJSON.Resource = [`${bucket.bucketArn}/*`, bucket.bucketArn];
        bucket.addToResourcePolicy(iam.PolicyStatement.fromJson(policyStatementJSON));
    }
}
```

#### **Content Security Policy Generation**

```typescript
// ✅ CORRECT - Dynamic CSP generation based on configuration
export function generateContentSecurityPolicy(
    storageResources: storageResources,
    authenticationDomain: string,
    apiUrl: string,
    config: Config.Config
): string {
    const connectSrc = ["'self'", "blob:", authenticationDomain, `https://${apiUrl}`];
    const scriptSrc = ["'self'", "blob:", authenticationDomain];

    // Add Cognito endpoints if enabled
    if (config.app.authProvider.useCognito.enabled) {
        connectSrc.push(`https://${Service("COGNITO_IDP").Endpoint}/`);
        scriptSrc.push(`https://${Service("COGNITO_IDP").Endpoint}/`);
    }

    // Add unsafe-eval if explicitly enabled
    if (config.app.webUi.allowUnsafeEvalFeatures) {
        scriptSrc.push(`'unsafe-eval'`);
    }

    // Add Location Services if enabled
    if (config.app.useLocationService.enabled) {
        connectSrc.push(`https://maps.${Service("GEO").Endpoint}/`);
    }

    return `default-src 'none'; connect-src ${connectSrc.join(" ")}; script-src ${scriptSrc.join(
        " "
    )}; ...`;
}
```

Add-on sources come from `addonCspSources()` (`lib/nestedStacks/addon/addonCsp.ts`): `connectSrc` and `frameSrc` are appended to their directives and `scriptSrc` is merged into `script-src`.

### **Lambda Builder Integration in Nested Stacks**

#### **Using Lambda Builders in Nested Stacks**

```typescript
// ✅ CORRECT - Integration pattern in nested stacks
export class ApiBuilderNestedStack extends cdk.NestedStack {
    constructor(scope: Construct, id: string, props: ApiBuilderNestedStackProps) {
        super(scope, id);

        // Build domain-specific Lambda functions using builders
        const createAssetFunction = buildCreateAssetFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources,
            props.config,
            props.vpc,
            props.subnets
        );

        const assetServiceFunction = buildAssetServiceFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources,
            sendEmailFunction, // Pass dependencies
            props.config,
            props.vpc,
            props.subnets
        );

        // Register routes into the cross-stack route registry. RestApi (ApiNestedStack)
        // renders the full registry into one OpenAPI spec on a single SpecRestApi.
        attachFunctionToApi(this, createAssetFunction, {
            routePath: "/assets",
            method: apigateway.HttpMethod.POST,
            registry: props.registry,
        });
    }
}
```

### **Best Practices for Lambda Builders and Constructs**

#### **Lambda Builder Rules**

1. **Domain Organization**: Group related Lambda functions in domain-specific builder files
2. **Consistent Patterns**: Use consistent patterns for environment variables, permissions, and VPC configuration
3. **Permission Helpers**: Use security helper functions for common permission patterns
4. **Dependency Injection**: Pass dependencies as parameters rather than creating them inside builders
5. **Configuration Driven**: Use configuration to control VPC, timeout, and memory settings

#### **Construct Rules**

1. **Single Responsibility**: Each construct should encapsulate a single logical unit of infrastructure
2. **Configurable**: Make constructs configurable through props interfaces
3. **Reusable**: Design constructs to be reusable across different contexts
4. **Default Props**: Provide sensible defaults while allowing customization
5. **Output Resources**: Expose created resources through public readonly properties

#### **Security Rules**

1. **Least Privilege**: Grant only the minimum permissions required
2. **KMS Integration**: Always use KMS encryption for sensitive resources
3. **TLS Enforcement**: Require TLS for all S3 and API communications
4. **CDK Nag Compliance**: Add justified suppressions for security rules
5. **Configuration Driven**: Use configuration to control security settings

## 🔐 **Custom Authorizer Pattern**

### **VAMS Custom Authorizer Standard**

VAMS uses a unified custom Lambda authorizer pattern for all API Gateway endpoints. This pattern replaces built-in CDK authorizers and provides enhanced security features.

#### **Custom Authorizer Architecture**

```
infra/lib/lambdaBuilder/authFunctions.ts
├── buildApiGatewayAuthorizerRestFunction()      # REST API REQUEST authorizer
└── buildApiOriginVerifyRotationFunction()       # Origin verification secret rotation (CloudFront deployments)

backend/backend/handlers/auth/
├── apiGatewayAuthorizerRest.py      # REST REQUEST authorizer (returns IAM policy)
└── apiOriginVerifyRotation.py       # Secrets Manager rotation: regional web ACL, then distribution

backend/backend/common/auth/
├── authorizerCore.py                # Shared auth logic (Cognito/external JWT, API key, IP)
├── clientIp.py                      # Trusted client-IP resolution + IP-range check
├── originVerify.py                  # CloudFront origin verification value (secret read, cache, compare)
└── apiEvent.py                      # REST→canonical event normalization shim

infra/config/config.ts
└── CUSTOM_AUTHORIZER_IGNORED_PATHS  # Paths that bypass authorization
```

#### **Custom Authorizer Features**

1. **Unified Authentication**: Supports both Cognito and External OAuth IDP
2. **IP Range Restrictions**: Optional IP-based access control
3. **Path-Based Bypass**: Configurable paths that skip authorization
4. **Token Caching**: Public key caching for performance optimization
5. **Comprehensive Logging**: AWS Lambda Powertools integration

#### **Configuration Pattern**

```typescript
// ✅ CORRECT - Custom authorizer configuration
export interface ConfigPublic {
    app: {
        authProvider: {
            authorizerOptions: {
                allowedIpRanges: string[][]; // [["min_ip", "max_ip"], ...]
            };
            useCognito: {
                enabled: boolean;
                // ... other Cognito settings
            };
            useExternalOAuthIdp: {
                enabled: boolean;
                // ... other External IDP settings
            };
        };
    };
}

// ✅ CORRECT - IP range validation in getConfig()
if (config.app.authProvider.authorizerOptions.allowedIpRanges) {
    for (let i = 0; i < config.app.authProvider.authorizerOptions.allowedIpRanges.length; i++) {
        const range = config.app.authProvider.authorizerOptions.allowedIpRanges[i];
        if (!Array.isArray(range) || range.length !== 2) {
            throw new Error(
                `Configuration Error: IP range at index ${i} must be an array of exactly 2 IP addresses [min, max]`
            );
        }
    }
}
```

#### **Lambda Builder Pattern for Authorizers**

```typescript
// ✅ CORRECT - Custom authorizer builder pattern
export function buildApiGatewayAuthorizerRestFunction(
    scope: Construct,
    lambdaAuthorizerLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "apiGatewayAuthorizerRest";

    // Determine auth mode based on configuration
    const authMode = config.app.authProvider.useCognito.enabled
        ? "cognito"
        : config.app.authProvider.useExternalOAuthIdp.enabled
        ? "external"
        : "cognito";

    // Build environment variables
    const environment: { [key: string]: string } = {
        AUTH_MODE: authMode,
        ALLOWED_IP_RANGES: JSON.stringify(
            config.app.authProvider.authorizerOptions.allowedIpRanges || []
        ),
        IGNORED_PATHS: JSON.stringify(CUSTOM_AUTHORIZER_IGNORED_PATHS),
    };

    // Add auth-specific environment variables
    if (config.app.authProvider.useCognito.enabled) {
        environment.USER_POOL_ID = "${cognito_user_pool_id}"; // Replaced at runtime
        environment.APP_CLIENT_ID = "${cognito_app_client_id}"; // Replaced at runtime
        // Extra accepted app clients (#1328): emitted ONLY when listed, so a deployment without
        // the option synthesizes the same authorizer
        const extraClients = config.app.authProvider.useCognito.additionalTokenAudiences;
        if (extraClients && extraClients.length > 0) {
            environment.ADDITIONAL_APP_CLIENT_IDS = JSON.stringify(extraClients);
        }
    }

    if (config.app.authProvider.useExternalOAuthIdp.enabled) {
        environment.JWT_ISSUER_URL =
            config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTIssuerUrl;
        environment.JWT_AUDIENCE =
            config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudience;
        // Claims compared with JWT_AUDIENCE, in order, and the user id claim ("" = chain)
        environment.JWT_AUDIENCE_CLAIMS = JSON.stringify(
            config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudienceClaims
        );
        environment.JWT_USER_ID_CLAIM =
            config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim;
        // Extra accepted audiences (#1328), same rule
        const extraAudiences = config.app.authProvider.useExternalOAuthIdp.additionalTokenAudiences;
        if (extraAudiences && extraAudiences.length > 0) {
            environment.JWT_ADDITIONAL_AUDIENCES = JSON.stringify(extraAudiences);
        }
    }

    const authorizerFunc = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.auth.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaAuthorizerLayer],
        timeout: Duration.minutes(1),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: environment,
    });

    // Grant API Gateway invoke permissions
    authorizerFunc.grantInvoke(Service("APIGATEWAY").Principal);
    globalLambdaEnvironmentsAndPermissions(authorizerFunc, config);

    return authorizerFunc;
}
```

#### **API Gateway Integration Pattern**

The REST API (v1) is one `SpecRestApi`, built by `RestApiGatewayConstruct` (`constructs/rest-api-gateway-construct.ts`) inside the RestApi stack (`ApiNestedStack`). The authorizer is not a CDK authorizer construct: `buildOpenApiSpec.ts` declares it as two REQUEST-type OpenAPI security schemes that both invoke the same authorizer Lambda, and every route in the registry carries one of them.

```typescript
// ✅ CORRECT - RestApiGatewayConstruct: authorizer Lambda, invoke role, spec, SpecRestApi
const authorizerFn = buildApiGatewayAuthorizerRestFunction(
    this,
    props.lambdaAuthorizerLayer,
    storageResources,
    config,
    props.vpc,
    props.subnets
);
if (config.app.authProvider.useCognito.enabled) {
    authorizerFn.addEnvironment("USER_POOL_ID", props.authResources.cognito.userPoolId);
    authorizerFn.addEnvironment("APP_CLIENT_ID", props.authResources.cognito.webClientId);
}

// Role API Gateway assumes to invoke the authorizer (the spec's authorizerCredentials)
const authInvokeRole = new iam.Role(this, "RestAuthorizerInvokeRole", {
    assumedBy: new iam.PrincipalWithConditions(Service("APIGATEWAY").Principal, {
        StringEqualsIfExists: { "aws:SourceAccount": config.env.account },
    }),
});
authorizerFn.grantInvoke(authInvokeRole);

const spec = buildOpenApiSpec(registry.list(), {
    authorizerFnArn: authorizerFn.functionArn,
    authorizerRole: authInvokeRole.roleArn,
    // ... region, partition, cors, endpointType, vpcEndpointIds, title, timeoutSeconds
});
this.restApi = new apigw.SpecRestApi(this, "Api", {
    apiDefinition: apigw.ApiDefinition.fromInline(spec),
    // ... endpointTypes, deploy: false (explicit Deployment + Stage)
});
```

```typescript
// ✅ CORRECT - buildOpenApiSpec.ts: two REQUEST schemes on the same authorizer Lambda
const SECURITY_SCHEME_NAME = "VamsAuthorizer"; // authenticated routes, 30s cache TTL
const ANON_SECURITY_SCHEME_NAME = "VamsAnonymousAuthorizer"; // anonymous routes, 900s cache TTL

// Every route names one scheme, so no route is left without an authorizer
op.security = [{ [r.allowAnonymous ? ANON_SECURITY_SCHEME_NAME : SECURITY_SCHEME_NAME]: [] }];

const spec: any = {
    // ... openapi, info, paths
    components: {
        securitySchemes: {
            [SECURITY_SCHEME_NAME]: {
                type: "apiKey",
                name: "Authorization",
                in: "header",
                "x-amazon-apigateway-authtype": "custom",
                "x-amazon-apigateway-authorizer": {
                    type: "request",
                    identitySource: "method.request.header.Authorization",
                    authorizerUri: lambdaProxyUri(
                        opts.partition,
                        opts.region,
                        opts.authorizerFnArn
                    ),
                    authorizerCredentials: opts.authorizerRole,
                    authorizerResultTtlInSeconds: AUTH_CACHE_TTL_SECONDS,
                },
            },
            // Same shape, keyed on the source IP: the authorizer always runs (IP-restriction
            // check) and an anonymous route never answers 401 for a missing Authorization header
            [ANON_SECURITY_SCHEME_NAME]: {
                // ... identitySource: "context.identity.sourceIp",
                //     authorizerResultTtlInSeconds: ANON_AUTH_CACHE_TTL_SECONDS
            },
        },
    },
};
```

The authorizer (`backend/backend/handlers/auth/apiGatewayAuthorizerRest.py`) returns an IAM policy. An authenticated Allow uses a wildcard resource scoped to the API and stage, so a cached result applies to every method; an ignored-path Allow is scoped to the ignored paths.

#### **Path-Based Authorization Bypass**

```typescript
// ✅ CORRECT - Define ignored paths as constants
export const CUSTOM_AUTHORIZER_IGNORED_PATHS = ["/api/amplify-config", "/api/version"];

// ✅ CORRECT - Anonymous endpoints register with allowAnonymous: true so the
// OpenAPI spec omits the authorizer security scheme for that route. The authorizer
// also bypasses CUSTOM_AUTHORIZER_IGNORED_PATHS at runtime as defense-in-depth.
export class AmplifyConfigLambdaConstruct extends Construct {
    public readonly lambdaFn: lambda.Function;
    constructor(parent: Construct, name: string, props: AmplifyConfigLambdaConstructProps) {
        // ... lambda function creation; RestApi (ApiNestedStack) registers the route:
        // registry.register({ path: "/api/amplify-config", method: HttpMethod.GET,
        //                     lambdaFn: this.lambdaFn, allowAnonymous: true });
    }
}
```

#### **REST API CORS and Resource Policy**

CORS on the REST API is set in **three** places because REST responses come from three layers (the migration from HTTP API v2 removed the automatic ACAO injection HTTP APIs performed):

1. **OPTIONS preflight** — `buildOpenApiSpec.ts` emits a per-path OPTIONS **MOCK** method with **no `security`** (a preflight must be unauthenticated) that returns `Access-Control-Allow-Origin` (and allow-headers/methods). If OPTIONS carried an authorizer, the preflight itself would get 401/403 with no CORS headers.
2. **Gateway-level responses** — `rest-api-gateway-construct.ts` adds `GatewayResponse` resources for `DEFAULT_4XX`, `DEFAULT_5XX` and `WAF_FILTERED` that inject ACAO. Authorizer denials (401/403), missing-auth-token, web ACL blocks, and errors are produced by API Gateway itself and never reach a Lambda, so `commonHeaders()` cannot cover them; without this a token-expiry 401 is CORS-blocked in the browser and looks like a CORS bug. The gateway responses come from `gatewayResponseDefinitions(corsHeaders)` and are created by `addGatewayResponses(scope, restApi, deployment, definitions)`, which makes the explicit Deployment depend on each response and adds the definitions to its logical id, because a gateway response reaches the stage only through a new deployment; a new gateway response goes in `gatewayResponseDefinitions`, never as a bare `new apigw.GatewayResponse`. `openApiGatewayResponses(definitions)` writes the same responses into the API definition as `x-amazon-apigateway-gateway-responses`: AWS CloudFormation imports the definition again whenever it changes, and the import resets every gateway response the definition omits to its default, while an unchanged `AWS::ApiGateway::GatewayResponse` is not applied again. The resources stay, so that no update deletes one after the import has set it. `WAF_FILTERED` answers a request the regional web ACL blocks at the stage with a `403` and the body `WAF_FILTERED_RESPONSE_TEMPLATE` (`{"message":"Request blocked by the deployment's AWS WAF web ACL","blockedBy":"waf","requestId":"$context.extendedRequestId"}`), which the CLI, the MCP server and the web client read as a block rather than a permission denial; a rule's own custom response, such as the rate rule's `429`, takes precedence (test: `infra/test/api/gatewayResponses.test.ts`).
3. **Lambda proxy response** — the handler adds ACAO to its own response body via `commonHeaders()`; API Gateway returns proxy responses verbatim.

**Resource policy** is always written explicitly to match `endpointType` (`buildOpenApiSpec.ts`): an `aws:SourceVpce`-restricted policy for `PRIVATE`, a public allow-all policy for `REGIONAL`. Amazon API Gateway does **not** remove a previously-set resource policy when an update omits one, so emitting it for both endpoint types ensures a `PRIVATE`↔`REGIONAL` switch overwrites the prior policy. A stale `PRIVATE` policy left on a now-`REGIONAL` API denies every request (including the CORS preflight) with `403 AccessDeniedException` at the resource-policy layer — a browser misreports this as a failed CORS preflight rather than an authorization error.

#### **CloudFront `/api/*` Fronting and the REST API Custom Domain**

`addBehaviorToCloudFrontDistribution()` (`staticWebApp/constructs/cloudfront-s3-website-construct.ts`) adds, in order, one behavior per `API_STAGE_PREFIXED_ROUTE_PATHS` entry (`/api/amplify-config`, `/api/version`) on an origin with `originPath: /api` and the custom `ApiCachePolicy` / `ApiOriginRequestPolicy` (construct ids fixed, so an update modifies them in place), then the `/api/*` catch-all on a second origin to the same host with no origin path, the managed `CachePolicy.CACHING_DISABLED` + `OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER`, and `readTimeout = min(apiGatewayTimeoutTime + 1, 60)`. `<cf>/api/{route}` therefore reaches stage route `/{route}`. Do not add a custom CloudFront cache or origin request policy for API traffic: an account holds a limited number of custom cache policies. `assertNoStagePrefixedRoutes()` (`rest-api-gateway-construct.ts`) fails synthesis when any other registered route begins with `/api/`, because the catch-all would forward its web path without the prefix (test: `infra/test/web/cloudFrontApiBehaviors.test.ts`).

**API origin verification (CloudFront deployments).** Both API origins carry the origin custom header `x-vams-origin-verify` (`Config.API_ORIGIN_VERIFY_HEADER_NAME`) with the `current` value of an AWS Secrets Manager secret, as the dynamic reference `{{resolve:secretsmanager:<arn>:SecretString:current::}}` (`apiOriginVerifyCurrentValueReference()`, `lib/helper/apiOriginVerify.ts`); CloudFront replaces a viewer header of the same name, and an origin custom header uses no policy quota. The secret lives in `ApiOriginVerifyStack` (`lib/apiOriginVerify-stack.ts`, `${name}-origin-verify-${baseStackName}`), created by `buildApiOriginVerifyStack()` from `bin/infra.ts` and the T1 harness before the regional WAF stack and the core stack, which both resolve it at deploy time and `addStackDependency()` on it; `CoreVAMSStack` throws when CloudFront is enabled without it. It is generated as `{"current": ...}` (64 alphanumerics, auto-named, DESTROY) and encrypted with the external CMK when `optionalExternalCmkArn` is set, otherwise (CMK on) with a key of that stack (RETAIN), because the VAMS key deploys later with the core stack, otherwise with `aws/secretsmanager`. The REGIONAL web ACL's rate rules get the scope-down `NOT (OR (header == current, header == current))` and its log redacts the header (see the WAF section). The REST authorizer gets `ORIGIN_VERIFY_SECRET_ARN` and `secretsmanager:GetSecretValue` on it (plus `kms:Decrypt` with a CMK; that grant and the rotation role's KMS grant carry `StringEquals` `kms:EncryptionContext:SecretARN` = the secret ARN, `apiOriginVerifySecretKmsConditions()`); `common/auth/originVerify.py` accepts `current` and `previous` of AWSCURRENT and `current` of AWSPENDING (constant-time compare, 300 s cache, one re-read per 5 s on a mismatch, nothing accepted when the read fails), and `clientIp.resolve_client_ip` reads the CloudFront forwarding headers only from a request carrying an accepted value. Rotation is in the StaticWeb nested stack: `buildApiOriginVerifyRotationFunction()` (`lambdaBuilder/authFunctions.ts`, handler `handlers/auth/apiOriginVerifyRotation.py`, outside the VPC since CloudFront and AWS WAF have no interface endpoint) and an L1 `CfnRotationSchedule` every `API_ORIGIN_VERIFY_ROTATION_DAYS` (45) days, so a value is accepted for at most two intervals (about 90 days), with `RotateImmediatelyOnUpdate: false` and an invoke permission whose `SourceAccount` is the deployment account. A rotation writes `{current: new, previous: old}` as AWSPENDING once the distribution is `Deployed`, sets the web ACL's two matches to new and old, waits 60 s, points both origin headers at new, and moves AWSCURRENT, after finishSecret has applied the web ACL and header changes again (no-op unless a stack update landed mid-rotation and put them back on old); a later stack update resolves the templates to AWSCURRENT, the state rotation leaves. Deployments without CloudFront emit none of this (tests: `infra/test/web/apiOriginVerify.test.ts`, `infra/test/security/apiOriginVerifyMirror.test.ts`, `backend/tests/common/auth/test_originVerify.py`, `test_clientIp_origin_verify.py`, `backend/tests/handlers/auth/test_apiOriginVerifyRotation.py`).

`app.api.apiGatewayRest.customDomain` (off by default) adds a Regional `apigw.DomainName` with the imported ACM certificate, the REST API's `SecurityPolicy_TLS13_1_2_2021_06` + `EndpointAccessMode BASIC` overrides outside the GovCloud mode (`TLS_1_2` inside it), a `BasePathMapping` from base path `api` to the stage, optional Route 53 A/AAAA alias records, and the root outputs `ApiCustomDomainUrl` / `ApiCustomDomainTarget`. `Config.apiCustomDomainHost(config)` is the single reader of the host: the amplify-config function returns `https://{host}/api/` as a build-time string (no reference to the API, so no cycle), and `generateContentSecurityPolicy()` adds `https://{host}` to `connect-src` beside the execute-api host. When the domain is enabled, `globalLambdaEnvironmentsAndPermissions` sets `API_CUSTOM_DOMAIN_NAME` (the host) and `API_CUSTOM_DOMAIN_BASE_PATH` (the stage name) on every Lambda it configures, the REST authorizer included: a proxy event routed through the domain keeps the base path in `path` (`/api/database`), and `normalize_event` (`backend/backend/common/auth/apiEvent.py`) strips it for events whose `requestContext.domainName` is the host, so handlers see the stage-relative path on every host; with the domain off neither variable is emitted. Validation in `getConfig()` (mirrored in ConfigBuilder `validation.ts`): host and certificate required, lowercase host, host different (case-insensitively) from the enabled CloudFront custom domain's and the enabled ALB's `domainHost`, `optionalHostedZoneId` empty or matching `ROUTE53_HOSTED_ZONE_ID_PATTERN`, certificate in `env.region` and `env.partition`, no `PRIVATE` endpoint, partition in `API_CUSTOM_DOMAIN_PARTITIONS` (`aws`, `aws-us-gov`) (tests: `infra/test/api/apiCustomDomain.test.ts`, `infra/test/config/apiCustomDomainValidation.test.ts`).

### **Custom Authorizer Development Rules**

#### **Standard 9: Use Custom Authorizer Pattern**

Register routes through `attachFunctionToApi()`; the REQUEST authorizer reaches each route through its OpenAPI security scheme, not through an authorizer construct on the route.

```typescript
// ✅ CORRECT - Authenticated route: the spec applies the VamsAuthorizer scheme
attachFunctionToApi(this, myFunction, {
    routePath: "/database/{databaseId}/things",
    method: apigateway.HttpMethod.GET,
    registry: registry,
});

// ✅ CORRECT - Anonymous route: the spec applies VamsAnonymousAuthorizer, and the path is also
// listed in CUSTOM_AUTHORIZER_IGNORED_PATHS, or the authorizer (which still runs the IP check)
// finds no token and denies it
attachFunctionToApi(this, publicFunction, {
    routePath: "/api/public-info",
    method: apigateway.HttpMethod.GET,
    registry: registry,
    allowAnonymous: true,
});

// ❌ INCORRECT - Don't use built-in authorizers or add a second authorizer construct
const builtInAuthorizer = new apigw.CognitoUserPoolsAuthorizer(this, "Authorizer", {
    cognitoUserPools: [userPool],
}); // VIOLATION
const httpAuthorizer = new apigwAuthorizers.HttpUserPoolAuthorizer("Authorizer", userPool); // VIOLATION
```

#### **Standard 10: Configure IP Restrictions Properly**

```typescript
// ✅ CORRECT - IP range configuration validation
if (config.app.authProvider.authorizerOptions.allowedIpRanges) {
    for (const range of config.app.authProvider.authorizerOptions.allowedIpRanges) {
        if (!Array.isArray(range) || range.length !== 2) {
            throw new Error(
                "Configuration Error: Each IP range must be an array of exactly 2 IP addresses [min, max]"
            );
        }
    }
}

// ❌ INCORRECT - Don't skip IP range validation
// No validation for IP ranges - VIOLATION
```

#### **Standard 11: Handle Path Bypass Correctly**

```typescript
// ✅ CORRECT - Use constants for ignored paths
import { CUSTOM_AUTHORIZER_IGNORED_PATHS } from "../../config/config";

// Pass to authorizer environment
environment.IGNORED_PATHS = JSON.stringify(CUSTOM_AUTHORIZER_IGNORED_PATHS);

// ❌ INCORRECT - Don't hardcode ignored paths
const ignoredPaths = ["/api/version"]; // VIOLATION - should use constant
```

## 📝 **Development Templates**

### **New Lambda Builder Template**

```typescript
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as iam from "aws-cdk-lib/aws-iam";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Config from "../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    grantReadWritePermissionsToAllAssetBuckets,
    suppressCdkNagErrorsByGrantReadWrite,
} from "../helper/security";

export function build[FunctionName]Function(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "[functionName]";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.[domain].${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,

        // VPC Configuration - Use global VPC settings
        vpc: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? vpc : undefined,
        vpcSubnets: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? { subnets: subnets } : undefined,

        environment: {
            // Handler-specific env vars only (resource names resolved from SSM)
            CUSTOM_CONFIG_VALUE: config.app.[feature].[setting].toString(),
        },
    });

    // DynamoDB Permissions
    storageResources.dynamo.[domain]StorageTable.grantReadWriteData(fun);
    // SSM resource name parameters grant via globalLambdaEnvironmentsAndPermissions

    // S3 Permissions
    grantReadWritePermissionsToAllAssetBuckets(fun, "read"); // "readWrite" only for a writer of asset locations
    storageResources.s3.assetAuxiliaryBucket.grantReadWrite(fun);

    // KMS Permissions
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);

    // Global Environment and Permissions
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);  // Injects VAMS_RESOURCE_PARAM_PREFIX + SSM grant

    // CDK Nag Suppressions
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    return fun;
}

export function build[FunctionName]WithDependenciesFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    dependentFunction: lambda.Function,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "[functionNameWithDependencies]";
    const fun = new lambda.Function(scope, name, {
        // ... standard configuration
        environment: {
            // ... standard environment variables
            DEPENDENT_FUNCTION_NAME: dependentFunction.functionName,
        },
    });

    // ... standard permissions

    // Grant invoke permissions to dependent functions
    dependentFunction.grantInvoke(fun);

    return fun;
}
```

### **New Construct Template**

```typescript
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { NagSuppressions } from "cdk-nag";
import * as Config from "../../config/config";

export interface [ConstructName]Props extends cdk.StackProps {
    readonly config: Config.Config;
    readonly customProperty?: string;
    readonly requiredProperty: string;
}

/**
 * Default properties for the construct
 */
const defaultProps: Partial<[ConstructName]Props> = {
    customProperty: "defaultValue",
};

/**
 * [Construct description and purpose]
 */
export class [ConstructName]Construct extends Construct {
    public readonly [outputResource]: [ResourceType];

    constructor(parent: Construct, name: string, props: [ConstructName]Props) {
        super(parent, name);

        // Merge with default properties
        const mergedProps = { ...defaultProps, ...props };

        // Validate required configuration
        this.validateConfiguration(mergedProps);

        // Create resources
        this.[outputResource] = this.createResources(mergedProps);

        // Add CDK Nag suppressions
        this.addNagSuppressions();
    }

    private validateConfiguration(props: [ConstructName]Props): void {
        if (!props.requiredProperty) {
            throw new Error("[ConstructName] requires requiredProperty to be specified");
        }

        // Add additional validation as needed
        if (props.config.app.[feature].enabled && !props.customProperty) {
            throw new Error("[ConstructName] requires customProperty when [feature] is enabled");
        }
    }

    private createResources(props: [ConstructName]Props): [ResourceType] {
        // Create the main resource
        const resource = new [ResourceType](this, "[ResourceName]", {
            // Resource configuration based on props
            property1: props.requiredProperty,
            property2: props.customProperty,

            // Configuration-driven properties
            enableFeature: props.config.app.[feature].enabled,
        });

        return resource;
    }

    private addNagSuppressions(): void {
        NagSuppressions.addResourceSuppressions(
            this.[outputResource],
            [
                {
                    id: "AwsSolutions-[RuleId]",
                    reason: "Detailed justification for why this suppression is needed in the VAMS context. Explain the security consideration and why this pattern is acceptable for VAMS use case.",
                },
            ],
            true
        );
    }
}
```

### **New Nested Stack Template**

```typescript
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as iam from "aws-cdk-lib/aws-iam";
import { Construct } from "constructs";
import { addIamNagSuppressions } from "../../helper/security";
import * as Config from "../../config/config";

export interface [FeatureName]Resources {
    lambda: lambda.Function;
    role: iam.Role;
    // Add other resources as needed
}

export interface [FeatureName]NestedStackProps {
    config: Config.Config;
    storageResources?: any; // Import proper type
    vpc?: ec2.IVpc;
    subnets?: ec2.ISubnet[];
}

export class [FeatureName]NestedStack extends cdk.NestedStack {
    public readonly [featureName]Resources: [FeatureName]Resources;

    constructor(scope: Construct, id: string, props: [FeatureName]NestedStackProps) {
        super(scope, id);

        // Validate configuration
        if (!props.config.app.[featureName].enabled) {
            throw new Error("Feature is not enabled in configuration");
        }

        // Create resources
        this.[featureName]Resources = this.createResources(props);

        // Add CDK Nag suppressions if needed
        this.addNagSuppressions();
    }

    private createResources(props: [FeatureName]NestedStackProps): [FeatureName]Resources {
        // Create IAM role
        const role = new iam.Role(this, "[FeatureName]Role", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AWSLambdaBasicExecutionRole"),
            ],
        });

        // Create Lambda function
        const lambdaFunction = new lambda.Function(this, "[FeatureName]Function", {
            runtime: Config.LAMBDA_PYTHON_RUNTIME,
            handler: "index.handler",
            code: lambda.Code.fromAsset("../backend/[featureName]"),
            role: role,
            memorySize: Config.LAMBDA_MEMORY_SIZE,
            timeout: cdk.Duration.minutes(15),
            environment: {
                // Add environment variables
            },
        });

        // Add VPC configuration if needed
        if (props.vpc && props.subnets) {
            // Configure VPC settings
        }

        return {
            lambda: lambdaFunction,
            role: role,
        };
    }

    private addNagSuppressions(): void {
        // Add justified, scoped CDK Nag suppressions. IAM4/IAM5 go through addIamNagSuppressions, which writes
        // them on the IAM resources each rule reads instead of on every resource under the scope.
        addIamNagSuppressions(this, [
            {
                id: "AwsSolutions-IAM4",
                reason: "The Lambda execution role uses the AWS managed basic execution policy for CloudWatch logging.",
                appliesTo: ["Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"],
            },
        ]);
    }
}
```

### **Configuration Addition Template**

```typescript
// Add to ConfigPublic interface in config.ts
export interface ConfigPublic {
    app: {
        // ... existing configuration
        [featureName]: {
            enabled: boolean;
            [specificSetting]: string;
            [advancedOptions]: {
                [option1]: number;
                [option2]: boolean;
            };
        };
    };
}

// Add validation in getConfig() function
if (config.app.[featureName].enabled) {
    if (!config.app.[featureName].[specificSetting] ||
        config.app.[featureName].[specificSetting] === "UNDEFINED") {
        throw new Error(
            "Configuration Error: [featureName] requires [specificSetting] when enabled"
        );
    }
}

// Add feature switch constant
export enum VAMS_APP_FEATURES {
    // ... existing features
    [FEATURE_NAME] = "[FEATURE_NAME]",
}
```

### **Core Stack Integration Template**

```typescript
// Add to CoreVAMSStack constructor
export class CoreVAMSStack extends cdk.Stack {
    constructor(scope: Construct, id: string, props: EnvProps) {
        super(scope, id, props);

        // ... existing stack creation

        // Add feature-specific nested stack
        if (props.config.app.[featureName].enabled) {
            const [featureName]NestedStack = new [FeatureName]NestedStack(
                this,
                "[FeatureName]",
                {
                    config: props.config,
                    storageResources: storageResourcesNestedStack.storageResources,
                    vpc: this.vpc,
                    subnets: this.subnetsIsolated,
                }
            );

            [featureName]NestedStack.addDependency(storageResourcesNestedStack);

            // Add feature switch
            this.enabledFeatures.push(VAMS_APP_FEATURES.[FEATURE_NAME]);

            // Add outputs if needed
            const [featureName]Output = new cdk.CfnOutput(this, "[FeatureName]Output", {
                value: [featureName]NestedStack.[featureName]Resources.lambda.functionArn,
                description: "[Feature description] Lambda function ARN",
            });
        }
    }
}
```

## 🚨 **Mandatory Rules**

### **Rule 1: Configuration MUST Be Validated**

```typescript
// ✅ ALWAYS DO THIS - Add validation in getConfig()
if (config.app.newFeature.enabled && !config.app.newFeature.requiredSetting) {
    throw new Error("Configuration Error: newFeature requires requiredSetting when enabled");
}

// ❌ NEVER DO THIS - Skip configuration validation
// No validation - VIOLATION
```

### **Rule 2: Feature Switches MUST Be Used**

```typescript
// ✅ CORRECT - Use feature switches for new features
if (props.config.app.newFeature.enabled) {
    this.enabledFeatures.push(VAMS_APP_FEATURES.NEW_FEATURE);
}

// ❌ INCORRECT - Don't hardcode feature enablement
const newFeatureStack = new NewFeatureStack(); // VIOLATION - should check config
```

In a fork, the same holds for `CUSTOM_APP_FEATURES` values returned from `buildCustomResources()`, gated on `infra/config/custom/customConfig.json`.

### **Rule 3: CDK Nag Suppressions MUST Be Justified**

```typescript
// ✅ CORRECT - Detailed justification
NagSuppressions.addResourceSuppressions(resource, [
    {
        id: "AwsSolutions-IAM5",
        reason: "This role requires wildcard permissions for dynamic S3 object access within the VAMS asset management system. The permissions are scoped to the specific asset buckets created by this deployment and follow the principle of least privilege for the VAMS use case.",
    },
]);

// ❌ INCORRECT - Generic or missing justification
NagSuppressions.addResourceSuppressions(resource, [
    { id: "AwsSolutions-IAM5", reason: "Required for functionality" }, // VIOLATION
]);
```

### **Rule 4: Stack Dependencies MUST Be Explicit**

```typescript
// ✅ CORRECT - Explicit dependency management
const dependentStack = new DependentStack(this, "Dependent", {
    dependency: baseStack.exportedResource,
});
dependentStack.addDependency(baseStack);

// ❌ INCORRECT - Implicit dependencies
const dependentStack = new DependentStack(this, "Dependent", {
    dependency: baseStack.exportedResource, // VIOLATION - no explicit dependency
});
```

### **Rule 5: Resources MUST Use Proper Encryption**

```typescript
// ✅ CORRECT - Choose the encryption type from the shared key
const kmsKey = storageResources.encryption.kmsKey;
const table = new dynamodb.Table(this, "Table", {
    encryption: kmsKey
        ? dynamodb.TableEncryption.CUSTOMER_MANAGED
        : dynamodb.TableEncryption.AWS_MANAGED,
    encryptionKey: kmsKey,
});

// ❌ INCORRECT - No encryption or default encryption
const table = new dynamodb.Table(this, "Table", {
    // VIOLATION - no encryption specified
});
```

### **Rule 6: Cross-Stack Resources MUST Use Service Helper**

```typescript
// ✅ CORRECT - Use service helper for cross-stack access
const resourceArn = ServiceHelper.getResourceArn();

// ❌ INCORRECT - Direct SSM parameter access
const resourceArn = ssm.StringParameter.valueFromLookup(this, "/path"); // VIOLATION
```

### **Rule 7: Documentation and Steering Files MUST Be Updated**

When making CDK infrastructure changes, update the corresponding documentation and steering files:

#### **Docusaurus Documentation Updates:**

-   **New config option** → Update `documentation/docusaurus-site/docs/deployment/configuration-reference.md`
-   **New config option** → Also mirror it into the interactive **ConfigBuilder** component (`documentation/docusaurus-site/src/components/ConfigBuilder/`) so the config generator stays in sync — see the component `README.md` for which files to touch (`schema.ts`, `defaults.ts`, `validation.ts`, `derived.ts`), then confirm the `infra/test/config/configBuilderSync.test.ts` drift check passes. An add-on field in the add-on config lane (`infra/config/addon/`) goes in its ConfigBuilder module `ConfigBuilder/addon/<addon>.ts` instead (fields, presets, rules, VPC-requiring features and normalizations, joined by `ConfigBuilder/addon/index.ts`), which the drift check covers with the files it splices into; its interface walker follows `config.ts`'s imports into `config/addon/`. The drift check only verifies `schema.ts` fields and `defaults.ts` presets — it covers **neither** `validation.ts` nor `derived.ts`, so both are kept in sync by review, not by the test. New/changed `getConfig()` validation logic must be hand-ported into `validation.ts` (an add-on module's rule into its ConfigBuilder module): a missing rule leaves the ConfigBuilder approving a config that then fails `cdk synth`, which is worse than no validation because the operator was told it was valid. `getConfig()` auto-mutations — assignments that rewrite the operator's config — must be mirrored into `derived.ts` when added or changed, and **deleted** from it when removed from `getConfig()`; a leftover mutation makes the builder keep rewriting the downloaded `config.json` in a way the deployment does not. Any `getConfig()` normalization is mirrored in `derived.ts`, or in the add-on's ConfigBuilder module for an add-on field (`applyDerived()` runs each one through `applyAddonDerived()`); nothing else may be. The core part of `applyDerived()` performs one auto-mutation today: the absent-key default of `useSystemGenAiMetadata.bedrockModels.inference.temperature`, which `getConfig()` resolves to `null` for a model that refuses a temperature (`BEDROCK_MODELS_WITHOUT_TEMPERATURE`), written when such a model is chosen and the field still holds the preset's `0.2` or is cleared; an add-on's steering names any normalization its module mirrors. Where `getConfig()` rejects a feature combination instead of assigning, the mirror is an error rule in `validation.ts` — a feature added to a constraint list such as the VPC-requiring set goes into that file's `VPC_REQUIRING_FEATURES` table (or the add-on module's list that `ADDON_VPC_REQUIRING_FEATURES` joins in), not into `derived.ts`. Two exclusions: rules reading a value the browser cannot see are out of scope — notably the `app.iamRoleConfig` checks, which validate the contents of `infra/config/policy/iamRoleConfig.json`. When checking the port, compare the config FIELD PATHS each rule references; the two files word the same rule differently, so matching on message text under-reports drift.
-   **New pipeline** → Create page in `pipelines/`, update `pipelines/overview.md` (built-in table **and** the VPC chart), `overview/features.md` (table and spelled-out count), `sidebars.ts`; when the pipeline adds a licensed dependency, base image, or model, add license entries to **both** `additional/notices.md` and the repo-root `NOTICE.md`. A pipeline whose bundle carries `isSystem: true` is also listed in `pipelines/system-pipelines.md`.
-   **New DynamoDB table** → Update `architecture/aws-resources.md`, `architecture/data-model.md`; add the resource-name constant to `infra/common/resourceParamKeys.ts`, `backend/backend/common/resourceNames.py`, AND `infra/deploymentDataMigration/tools/ssm_resource_lookup.py` (data-migration scripts resolve names from the published SSM parameters), then register the descriptor in `resourceNameRegistry` in `storageBuilder-nestedStack.ts`. Same three-way constants update for new audit CloudWatch log groups. Deprecated tables kept for migration move to `RESOURCE_PARAM_KEYS.dynamoTablesLegacy` (published under `dynamoTables/legacy/`). An add-on table is created in the add-on's own nested stack, spreading `addonDynamoDbTableDefaults(kmsKey)` (`infra/lib/nestedStacks/addon/addonStackHelpers.ts`, held to the core table properties by `infra/test/addon/addonDynamoDbTableDefaults.test.ts`) with the storage key imported by ARN, and its name goes in the add-on lane instead: a key in `infra/common/addonResourceParamKeys.ts`, mirrored in `AddonResourceKeys` (`backend/backend/common/addonResourceNames.py`), published by the add-on stack with `publishAddonResourceName()` under `resourceNames/addon/`; `ssm_resource_lookup.py` carries no add-on key, and the table is documented on the add-on's resources page. Exception: a table whose records must outlive an add-on's disable is created in the storage stack with a generic name, follows the core steps (three-way constants included), and is granted only by the add-on's Lambda builders.
-   **New or changed S3 bucket** → Update the Amazon S3 Buckets table in `architecture/aws-resources.md` (including its removal policy and whether it has a custom/fixed name) and the bucket list in `deployment/uninstall.md`
-   **New or changed CloudWatch log group** → Update the Amazon CloudWatch section in `architecture/aws-resources.md` and the log group cleanup in `deployment/uninstall.md`
-   **New nested stack** → Update `architecture/details.md`
-   **New feature switch** → Update the feature-flag tables in `overview/features.md` **and** `architecture/details.md` (both must list every `VAMS_APP_FEATURES` member), the CLI `FEATURE_*` mirror in `tools/VamsCLI/vamscli/constants.py`, and `web/src/common/constants/featuresEnabled.ts`
-   **New external configuration/policy file** (e.g. `config/policy/iamRoleConfig.json`) → Add it to the "Additional configuration files" table in `deployment/configuration-reference.md`, document the `config.json` flag that enables it, and explain the file structure.
-   **New or reclassified add-on** → The pages in the `DOCUMENTATION_WORKFLOW.md` "New or reclassified add-on" row: `developer/addons-overview.md`, the add-on's own pages under `developer/addon/`, and the core pages that point to them.

:::note[Document two independent properties: removal policy and custom name]
When adding or changing a storage resource (Amazon S3 bucket, Amazon DynamoDB table) or Amazon CloudWatch log group, document **both** of these properties in `architecture/aws-resources.md`, and reflect them in `deployment/uninstall.md`:

1. **Removal on teardown** — `RemovalPolicy.RETAIN` (survives `cdk destroy`, needs manual deletion) vs. `RemovalPolicy.DESTROY` (removed automatically; pair S3 buckets with `autoDeleteObjects: true`).
2. **Custom name (redeploy-collision flag)** — Whether the resource sets an explicit name (`bucketName`, `tableName`, `logGroupName`, including deterministic `generateUniqueNameHash` names). Only explicitly named resources can cause a **name collision on redeploy** with the same configuration name and account.

These axes are independent. A resource that is **retained but auto-named** (for example, the VAMS asset, auxiliary, artefacts, and access logs buckets, the web app access logs bucket on CloudFront, and all DynamoDB tables) does **not** need to be deleted before redeploying with the same config — leave it unless you intend to remove the data. A resource with a **custom/fixed name** (for example, the ALB web app bucket and its access logs bucket, named for the domain host, the access logs bucket retained by every teardown; and all `/aws/vendedlogs/...` log groups) **must** be flagged so operators delete any orphaned copy before redeploying.

The **VAMS-generated KMS CMK** (`useKmsCmkEncryption.enabled` with no `optionalExternalCmkArn`) is `RemovalPolicy.RETAIN` — it must outlive the retained tables and buckets it encrypts, so deleting it is a deliberate operator step taken after that data is removed. It is **not** redeploy-collision relevant: it carries no `kms.Alias` and is addressed only by its generated key id, so a retained key never collides with the key a redeploy creates. Adding a `kms.Alias` would void that property.

**Staged objects in the auxiliary bucket expire through a lifecycle rule on their prefix.** A handler that writes a short-lived object to the auxiliary bucket (a staged export payload, a pipeline scratch object, a marker) and cannot always delete it itself gets a prefix-scoped rule in `storageBuilder-nestedStack.ts`. The bucket is versioned, so each prefix carries two rules: `expiration` with `noncurrentVersionExpiration`, and `expiredObjectDeleteMarker`. The prefix is a `config.ts` constant that the handler's grant and the rule both read. **A VAMS-owned top-level prefix in the auxiliary bucket starts with `vams.`**: preview and viewer data is keyed under `{databaseId}/`, and a database ID (`^[-_a-zA-Z0-9]{3,63}$`) cannot contain a dot, so a `vams.` prefix and its lifecycle rules never reach a database's data. Prefixes in use: `{databaseId}/` (previews and viewer data), `pipelines/` (pipeline working files and markers), and `vams.assetExports/<databaseId>/<assetId>/<id>.json` (staged asset export payloads, read only through a presigned URL). An object handed out through a presigned URL expires after the URL can no longer work: `ASSET_EXPORT_STAGING_PREFIX` (`vams.assetExports/`) expires after `ASSET_EXPORT_STAGING_EXPIRATION_DAYS` (8), derived from `PRESIGNED_URL_MAX_TIMEOUT_SECONDS`, with its noncurrent versions and expired delete markers; the bucket-wide abort-multipart rule covers it too. Those rules are on in every deployment, and `infra/test/storage/assetExportStagingExpiry.test.ts` pins each of them across the shipped templates, plus a guard that the prefix cannot match the database ID pattern.

**Add-on resources follow the same two properties** but are documented on the add-on's own pages: every resource an add-on creates — including anything it registers outside CloudFormation, recorded as "not a stack resource" with the step that removes it — goes on the add-on's resources page (`docs/developer/addon/<addon>/resources.md`), and its teardown on the add-on's uninstall page. `aws-resources.md` ("Add-on Resources") and `uninstall.md` ("Pre-uninstall: add-ons") point to those pages and list no add-on resource. Each add-on's steering names the resources its pages carry.
:::

#### **Cross-Steering File Updates:**

When changes affect development standards, architecture patterns, or quality requirements:

1. Update **all** affected CLAUDE.md files (root, web/, backend/, infra/, tools/VamsCLI/, documentation/)
2. Update the `.kiro/steering/` version of affected workflow files
3. Keep `WEB_DEVELOPMENT_WORKFLOW.md`, `WEB_FRONTEND.md`, `BACKEND_CDK_DEVELOPMENT_WORKFLOW.md`, `CDK_DEVELOPMENT_WORKFLOW.md`, `CLI_DEVELOPMENT_WORKFLOW.md`, and `DOCUMENTATION_WORKFLOW.md` aligned when cross-component patterns change, and each add-on's `ADDON_<ADDON>.md` file aligned with that add-on's own `CLAUDE.md` files
4. Update any Claude Code skills in `.claude/commands/` that scaffold or reference the changed rule, pattern, checklist, or file path (see root `CLAUDE.md` Rule 12 for the skill-to-steering mapping) — a stale skill actively scaffolds outdated code

---

### **Rule 8: Names and Logical Ids MUST NOT Be Hashed From a Token**

`generateUniqueNameHash(stackName, account, identifier)` must receive RESOLVED strings. A CDK Token
(`fn.functionArn`, `role.roleArn`, a nested stack's `stackName`) stringifies to `${Token[TOKEN.n]}`, an
allocation counter, so the hash encodes construct-creation order and changes whenever anything earlier in
the tree allocates a different number of tokens. Used as a logical id, that replaces the resource on every
deploy; used as a `name`, it renames -- and so replaces -- the live resource. Two synths of one unchanged
configuration produced different values at every site that did this (7 of 47 API Gateway invoke
permissions, both OpenSearch Serverless access policies).

The helper **throws** on a Token, so a new site fails at synth with the argument named. Pass
`construct.node.path` (unique and fixed by the code) or a literal that names the resource. Guard:
`infra/test/security/hashedNamesAreDeterministic.test.ts` synthesizes the same template twice in one
process -- the case where the token counter does not reset -- and requires identical ids and names.

### **Rule 9: Data Migration Scripts MUST NOT Carry Committed Tests**

`infra/deploymentDataMigration/` holds operator-run, one-shot scripts. Nothing matching `test_*.py`,
`*_test.py`, `conftest.py`, a `tests/` directory, or a pytest configuration is committed under it. A
transform is verified against a deployment -- `--dry-run`, then the real run, then the API and the tables
the step reports on. Unit-style checks written while developing a transform (a `moto` seed per row shape,
a Lambda fake) are run locally and left uncommitted: the scripts run once per upgrade against live data,
where a `moto` table shape drifts from the real one without anything failing, and a test tree there is one
pytest never collects (no configuration, no `__init__.py`), so it decays silently. The repository-level
contract for the scripts -- wrapper exit-status propagation, the README's IAM policy, the step names the
upgrade guide documents -- lives in `infra/test/platform/migrationTooling.test.ts`; a new cross-cutting
migration guarantee goes there. A step's own read-only report logic can run against a fake table through a
standard-library harness under `infra/test/platform/fixtures/` (`bucketReadConstraintsHarness.py`,
`retirementConstraintReportHarness.py`), driven by a jest test beside `migrationTooling.test.ts`; the
`systemPipelineRetirement` report also lists role and user constraints whose criteria name a retired
pipeline id (`find_constraints_naming_retired_pipelines`; report only, nothing is repointed). Guard:
`infra/test/platform/migrationNoCommittedTests.test.ts`. Tests of a step's behaviour live in the backend test tree, which pytest collects: `backend/tests/common/test_migration_data_harness.py` runs the script's `main()` against a `moto` copy of a 2.6.7-shaped deployment, `test_migration_helper_parity.py` pins every copy of an asset-location helper in the scripts to `common.assetLocations` (add a new copy to its `ONE_ARGUMENT` or `TWO_ARGUMENTS` table), and `test_migration_wrapper_flags.py` pins the wrappers' flags and `-Steps` list to the script's parser.

### **Rule 10: Asynchronous Work Runs on the Workflow Engine or a Job Kind**

New asynchronous or long-running processing runs through the core workflow engine, or registers a kind with the core Jobs framework (`backend/backend/common/jobs`; lanes `common/jobKinds.py`, `common/addonJobKinds.py` and `custom/customJobKinds.py`, with their deploy side in `infra/common/jobKinds.ts`, `addonJobKinds.ts` and `customJobKinds.ts`; routes `/jobs`). A feature does not add its own job table, status vocabulary, cancel route or polling route. A feature tracks its run by storing the run or backend id on its job and reading it at read time (`reconcile`); it does not register a callback in core. A feature-specific job API needs a maintainer exception recorded on the issue. A job kind's params model is Pydantic v1, it passes its authorization hooks explicitly (`NO_EXTRA_CHECKS` says on purpose that it adds none), its Tier 2 checks map onto existing permission objects, and the framework checks GET on the asset of a scoped job itself. Core job code names no add-on and no pipeline (`backend/tests/common/jobs/test_core_names_nothing.py`). See `documentation/docusaurus-site/docs/api/jobs.md`.

## 📚 **Detailed Implementation Guide**

### **Adding New Configuration Options**

Every module-level constant in `config.ts`, and in each add-on configuration module under `config/addon/`, is declared at the top of the file, after the imports and before the first function, in one of its two sections: **Constants that shape the deployment** (a value that reaches synthesized infrastructure — imported by `lib/` or `bin/`, or written into the config object by `getConfig()`), then **Constants used only to check configuration** (the patterns, limits and allowed-value lists `getConfig()` and its validators compare against). A new constant goes into the section that matches its use, never beside the function that reads it; `test/config/configConstantsLayout.test.ts` fails on a constant declared below the first function, interface or type, and on a constant `lib/` or `bin/` imports that is declared in the checks section.

An add-on whose block lives in the add-on config lane takes Steps 1 and 2 in its own module under `config/addon/` (its interfaces, defaults and validation), which `config/addon/addonConfig.ts` joins into `ConfigPublic.app.addons` through `ConfigAddonLane`; `getConfig()` calls the lane's defaults, CodeBuild-partition warning, VPC-requiring-features and validation functions. Its switch goes in `common/addonAppFeatures.ts` (`ADDON_APP_FEATURES`), pushed by `AddonBuilderNestedStack.enabledFeatures`, rather than in Step 3's core enum.

#### **Step 1: Define Configuration Interface**

```typescript
// config.ts - Add to ConfigPublic interface
export interface ConfigPublic {
    app: {
        newFeature: {
            enabled: boolean;
            mode: "basic" | "advanced";
            settings: {
                timeout: number;
                retries: number;
            };
        };
    };
}
```

#### **Step 2: Add Configuration Validation**

```typescript
// config.ts - Add to getConfig() function
if (config.app.newFeature.enabled) {
    if (
        config.app.newFeature.settings.timeout < 1 ||
        config.app.newFeature.settings.timeout > 900
    ) {
        throw new Error(
            "Configuration Error: newFeature timeout must be between 1 and 900 seconds"
        );
    }

    if (config.app.newFeature.mode === "advanced" && !config.app.newFeature.settings.retries) {
        throw new Error("Configuration Error: advanced mode requires retry configuration");
    }
}
```

#### **Step 3: Add Feature Switch**

```typescript
// vamsAppFeatures.ts
export enum VAMS_APP_FEATURES {
    NEW_FEATURE = "NEW_FEATURE",
}

// core-stack.ts - Add to constructor
if (props.config.app.newFeature.enabled) {
    this.enabledFeatures.push(VAMS_APP_FEATURES.NEW_FEATURE);
}
```

#### **Step 4: Update Documentation and the ConfigBuilder**

The docs-site config generator is a hand-maintained mirror of `config.ts` — it does **not** auto-update. After adding the option:

1. Document it in `documentation/docusaurus-site/docs/deployment/configuration-reference.md`.
2. Update the **ConfigBuilder** component (`documentation/docusaurus-site/src/components/ConfigBuilder/`):
    - `schema.ts` — add a `FIELDS` entry (path + label + input kind + section).
    - `defaults.ts` — add the default (kept deep-equal to all three of `config.template.commercial.json` / `config.template.govcloud.json` / `config.template.eusovereign.json`).
    - `validation.ts` — add a `Rule` mirroring any new `throw new Error(...)` / `console.warn(...)` you added in `getConfig()`. Each rule section anchors to the `getConfig()` block it mirrors by quoting that block's leading comment or error-message text, not by line number.
    - `derived.ts` — mirror any `getConfig()` auto-mutation you added or changed (an assignment that rewrites the operator's config), and **delete** any that `getConfig()` does not perform. The core `getConfig()` rewrites some operator values that `derived.ts` does not mirror (`infra/CLAUDE.md`, Development Rules, 1. Configuration Changes, item 9, lists them; the builder warns about the two it can see). The core part of `applyDerived()` performs one normalization today: `getConfig()` resolves an absent `useSystemGenAiMetadata.bedrockModels.inference.temperature` to `null` when the analysis or text model refuses a temperature (`BEDROCK_MODELS_WITHOUT_TEMPERATURE`), and the builder writes that `null` when such a model is chosen and the field still holds the preset's `0.2` or is cleared. A feature added to a `getConfig()` constraint list such as the VPC-requiring set belongs in `validation.ts`'s `VPC_REQUIRING_FEATURES` table instead.
    - An add-on field in the add-on config lane goes in its module `ConfigBuilder/addon/<addon>.ts` instead of the four files above (fields, presets, rules, VPC-requiring features and normalizations, joined by `ConfigBuilder/addon/index.ts`); `applyDerived()` runs its normalizations through `applyAddonDerived()`.
3. Run `cd infra && npm test` — the `configBuilderSync.test.ts` drift check deep-equals `defaults.ts` against the templates and asserts every `ConfigPublic` leaf has a form field. **Note:** the test covers only `schema.ts` (fields) and `defaults.ts` (presets); it validates neither `validation.ts` nor `derived.ts` against `getConfig()`, except that `configBuilderVpcRequiringFeatures.test.ts` holds the core `VPC_REQUIRING_FEATURES` labels to the ones `getConfig()` pushes. Keeping those two in step with `getConfig()`'s `throw`/`warn` logic and its auto-mutations is a manual, review-enforced task — a stale, missing, or leftover rule will not be caught by any test.

### **Creating New Nested Stacks**

#### **Step 1: Create Nested Stack File**

```typescript
// lib/nestedStacks/newFeature/newFeature-nestedStack.ts
export class NewFeatureNestedStack extends cdk.NestedStack {
    public readonly newFeatureResources: NewFeatureResources;

    constructor(scope: Construct, id: string, props: NewFeatureNestedStackProps) {
        super(scope, id);

        this.newFeatureResources = this.createResources(props);
    }
}
```

#### **Step 2: Integrate with Core Stack**

```typescript
// core-stack.ts - Add to constructor
if (props.config.app.newFeature.enabled) {
    const newFeatureStack = new NewFeatureNestedStack(this, "NewFeature", {
        config: props.config,
        storageResources: storageResourcesNestedStack.storageResources,
    });

    newFeatureStack.addDependency(storageResourcesNestedStack);
}
```

### **Managing Resource Dependencies**

#### **Step 1: Define Resource Interfaces**

```typescript
export interface NewFeatureResources {
    lambda: lambda.Function;
    table: dynamodb.Table;
    bucket: s3.Bucket;
}
```

#### **Step 2: Export Resources**

```typescript
export class NewFeatureNestedStack extends cdk.NestedStack {
    public readonly newFeatureResources: NewFeatureResources;

    // Resources are automatically available to parent stack
}
```

#### **Step 3: Use in Dependent Stacks**

```typescript
const dependentStack = new DependentStack(this, "Dependent", {
    newFeatureResources: newFeatureStack.newFeatureResources,
});
dependentStack.addDependency(newFeatureStack);
```

## ✅ **Quality Assurance Checklist**

### **Before Implementation**

-   [ ] Configuration requirements clearly defined
-   [ ] Feature switch strategy planned
-   [ ] Stack dependencies mapped
-   [ ] Security requirements identified
-   [ ] Performance impact assessed

### **During Implementation**

-   [ ] Configuration interfaces updated
-   [ ] Feature switches implemented
-   [ ] Nested stack patterns followed
-   [ ] Resource sharing properly implemented
-   [ ] CDK Nag compliance maintained
-   [ ] Dependencies explicitly managed

### **After Implementation**

-   [ ] Unit tests written and passing
-   [ ] CDK synth completes successfully
-   [ ] CDK diff reviewed
-   [ ] Security review completed
-   [ ] Documentation updated
-   [ ] Configuration guide updated

## 🔍 **Code Review Checklist**

### **Architecture Compliance**

-   [ ] Follows nested stack patterns
-   [ ] Uses proper configuration management
-   [ ] Implements feature switches correctly
-   [ ] Manages dependencies explicitly

### **Security**

-   [ ] CDK Nag suppressions justified
-   [ ] Encryption properly implemented
-   [ ] IAM follows least privilege
-   [ ] No hardcoded secrets or credentials

### **Code Quality**

-   [ ] TypeScript types properly defined
-   [ ] Error handling comprehensive
-   [ ] Code comments and documentation
-   [ ] Consistent naming conventions

### **Testing**

-   [ ] Unit tests cover new functionality
-   [ ] Integration tests validate stack deployment
-   [ ] Configuration combinations tested
-   [ ] Feature switches tested

## 🚀 **Deployment Checklist**

### **Pre-Deployment**

-   [ ] Configuration validated
-   [ ] `npm run check.quotas [-- --config-file <name>]` (`infra/scripts/assertDeployQuotas.ts`) exits `0`: it checks the API Gateway `L-E5AE38E3` quota and, when `app.addStackCloudTrailLogs` is not `false`, the Region's CloudTrail trail count against the fixed 5-per-Region limit (`checkCloudTrailTrails`; a core stack that already holds a trail passes; fewer than 5 home-Region trails that reach 5 with shadow trails, i.e. multi-Region or organization trails homed elsewhere, is UNKNOWN, exit `2`, naming them). With `useGlobalVpc` importing a VPC (with or without `useForAllLambdas`), it also compares the free addresses of each imported isolated, private and public subnet with what the enabled features need (`checkImportedSubnetAddresses` and `estimateSubnetAddresses` in `scripts/subnetAddressEstimate.ts`, figures from the networking page; FAIL below the low-end, WARN below the high-end or when the core stack already exists). Exit `1` means the deploy would fail, `2` that a check could not run
-   [ ] CDK synth successful
-   [ ] CDK diff reviewed
-   [ ] Security review completed
-   [ ] Backup strategy confirmed

### **Deployment Process**

-   [ ] Deploy to test environment first
-   [ ] Validate functionality
-   [ ] Monitor CloudWatch logs
-   [ ] Verify feature switches work
-   [ ] Test rollback procedures

### **Post-Deployment**

-   [ ] Verify all resources created
-   [ ] Test end-to-end functionality
-   [ ] Monitor performance metrics
-   [ ] Update documentation
-   [ ] Notify stakeholders

## 🌍 **Partition Portability (Commercial / GovCloud / EU Sovereign)**

VAMS deploys to `aws`, `aws-us-gov`, `aws-eusc` (EU Sovereign Cloud, region `eusc-de-east-1`), and potentially `aws-cn` / `aws-iso*`. Partition defects are invisible in commercial synth and unit tests, and usually surface as a `CREATE_FAILED` **mid-deploy**, rolling back the whole core stack (~30 min).

### **`govCloud.enabled` is the restricted-partition flag, not a GovCloud flag**

**Both `config.template.govcloud.json` and `config.template.eusovereign.json` set `app.govCloud.enabled: true`**; only commercial sets `false`. Read it as "this partition has reduced service/feature capability" — gating a capability downgrade on it covers EU Sovereign automatically.

-   Use `config.app.govCloud.enabled` for a downgrade shared by every restricted partition (the EventSourceMapping tag strips, the Cognito feature downgrades, the API Gateway TLS-policy skip).
-   Use `config.env.partition` / `Partition()` when the decision must hold regardless of operator flag hygiene, or is genuinely partition-specific (the commercial-only EventBridge bus CMK, the SAML and Deadline Cloud `=== "aws"` gates, the `aws-eusc` OpenSearch version pick).
-   **Never write `Partition() === "aws-us-gov"`** — it misses EU Sovereign. When a deny-list is needed, name every restricted partition explicitly (the VPC builder's Cognito-PrivateLink check is the model: it excludes `aws-us-gov`, `aws-eusc`, `aws-iso*` while still allowing `aws-cn`, where the service exists).

> **Validated in `getConfig()`:** a restricted-partition deployment (`aws-us-gov`, `aws-eusc`, `aws-iso*`) with `app.govCloud.enabled` not `true` is rejected, and the ConfigBuilder mirrors it (`restricted-partition-requires-govcloud-flag`). Without that check the deployment would pass synth, then fail at the first EventSourceMapping with "Tags not supported in request."

### **Checklist for new infrastructure**

1. **Event source mappings — never call `fun.addEventSource()` unconditionally.** CDK stamps the stack tags onto the underlying `AWS::Lambda::EventSourceMapping`, which GovCloud/EU Sovereign Lambda rejects. This covers SQS (`eventSourceArn`) and DynamoDB streams (`tableStreamArn`) alike; it is the only CFN resource type in VAMS needing a property stripped for partition reasons.

    ```typescript
    queue.grantConsumeMessages(fun); // addEventSource() did this implicitly; do it explicitly now
    if (config.app.govCloud.enabled) {
        const esm = new lambda.EventSourceMapping(scope, "MyQueueSqsEventSource", {
            eventSourceArn: queue.queueArn,
            target: fun,
            batchSize: 10,
            maxBatchingWindow: Duration.seconds(3),
        });
        (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride("Tags");
    } else {
        fun.addEventSource(
            new eventsources.SqsEventSource(queue, {
                batchSize: 10,
                maxBatchingWindow: Duration.seconds(3),
            })
        );
    }
    ```

    No CDK aspect can do this for you — the L1 is created lazily inside `addEventSource()`, after aspects finish visiting the tree. Regression coverage: `infra/test/partition/eventSourceMappingGovCloudTags.test.ts`. For an add-on that no shipped template enables, the paired synth enables it through a mutate hook and selects the add-on's resources by difference against the add-on-off synth, in a test under `infra/test/addon/<addon>/`.

2. **Never hardcode a partition, DNS suffix, or region.** Use `Service("X").ARN(...)` / `.Endpoint` / `.Principal`, `IAMArn(name)`, `Partition()`. Suffixes differ (`.amazonaws.com`, `.amazonaws.com.cn`, **`.amazonaws.eu`** for `aws-eusc`, `.c2s.ic.gov`, …), while service **principals** stay `.amazonaws.com` in `aws-us-gov` and `aws-eusc` — so a literal `ServicePrincipal("lambda.amazonaws.com")` happens to work there but is wrong in `aws-cn`/ISO.

3. **A new `Service()` call means checking `SERVICE_LOOKUP` coverage.** `ServiceFormatter` **throws** at synth (`Service ${name} not found in partition ${partition}`) when the partition entry is missing. `AOSS`, `GEO`, `CLOUDFRONT`, and `COGNITO_HOSTED_UI` are not present for every partition. Resolve it one of two ways — a product decision, not a mechanical one: **add the partition entry** in `infra/lib/helper/const.ts` if the service exists there, or **forbid the feature in `getConfig()`** if it does not. Prefer the validation when the service is genuinely unavailable, because a `Service ${name} not found` throw names the service rather than the configuration field that caused it and sends the operator to the wrong file. Worked example: OpenSearch Serverless is not offered in the EU Sovereign Cloud, so `getConfig()` rejects `openSearch.useServerless.enabled` for `aws-eusc` and points at `useProvisioned`.

4. **Gate unavailable services in `getConfig()`** so a bad combination fails at synth with a clear message rather than mid-deploy; mirror the rule into `ConfigBuilder/validation.ts` by hand. Vector search is the allow-list form: `VECTOR_SEARCH_PARTITIONS` (`aws`, `aws-us-gov`) in `config/config.ts` names the partitions that offer DynamoDB vector search with an Amazon Bedrock embedding model, and `getConfig()` refuses `app.vectorSearch.enabled` in every other partition (ConfigBuilder rule `vector-search-partition`).

    **Lambda recursive loop detection** exists in `aws` and `aws-eusc`, not in `aws-us-gov`. Four functions set `recursiveLoop: ALLOW` in those two partitions and omit the property elsewhere, each because it continues its own work and bounds that chain in code: the compliance job (`complianceJobRecursiveLoop()` in `infra/lib/lambdaBuilder/complianceFunctions.ts`; each job counts its runs against a limit derived from its size), and the vector reindexer, vector indexer and system-workflow launcher (`vectorSelfContinuationRecursiveLoop()` in `infra/lib/lambdaBuilder/osVectorSearchFunctions.ts`; `MAX_RUN_INVOCATIONS`, `MAX_CONTINUATION_HOPS`, `MAX_SLOT_WAITS`), which send the step past the cap to their DLQ. Bucket sync keeps the detection (it writes no object back to its bucket). Every other function keeps the default (mirrors `infra/CLAUDE.md` `storageResources`).

5. **Cross-Region AWS PrivateLink is commercial-only.** A cross-Region interface endpoint (`serviceRegion` on `InterfaceVpcEndpoint`) exists in the `aws` partition only. The cross-Region Amazon S3 endpoint the VPC builder adds for an external asset bucket in another Region is gated in `getConfig()` on `config.env.partition !== "aws"` (not `govCloud.enabled`); `app.useGlobalVpc.addCrossRegionS3Endpoints: false` is the operator's way through, and the bucket's notification topics still come from its per-Region `CrossRegionBucketNotificationsStack`. Paired assertion: `infra/test/vpc/crossRegionS3Endpoint.test.ts`. The VPC builder and the isolated-subnet pipelines' `vamsExecute` builders both read `Config.crossRegionS3EndpointRegions(config)`, so with the flag off the pipelines' `CROSS_REGION_S3_ENDPOINT_REGIONS` is empty and their input gate rejects every cross-Region input (`infra/test/pipelines/isolatedPipelinesCrossRegionEndpointEnv.test.ts`).

6. **Service versions and model ids can differ.** `OPENSEARCH_VERSION_EUSOVEREIGN` (2.19 vs 3.5) is selected on `Partition() === "aws-eusc"`; the Bedrock model id is downgraded in both restricted templates.

7. **Update all three config templates together** — `commercial`, `govcloud`, `eusovereign`. `useFips` is the one capability flag where the restricted templates disagree (`true` GovCloud, `false` EU Sovereign). It only adds the AWS KMS FIPS interface endpoint, and `getConfig()` warns when it is `true` in `aws-eusc`, which offers FIPS endpoints for only four services (AWS KMS, Amazon EFS, Amazon ElastiCache and AWS WAF).

8. **No internet egress at build time.** A `curl`/download in a Docker bundling command pinned to a commercial S3 host fails on a restricted-partition build host.

9. **IAM resource matching is case-sensitive, and the log-read grant is config-driven.** The execution logs view (`executionLogs`) reads registered sub-process logs only from the groups in `app.pipelines.executionLogReadPrefixes`, used verbatim as IAM resource names (`workflowFunctions.ts` `buildExecutionLogsFunction`), plus the shared workflow log group and the `*<name>*` pattern; the list and details reconcile reads only those two. The default list carries both state-machine casings (`/aws/vendedlogs/VAMSStateMachine-*`, `/aws/vendedlogs/VAMSstateMachine-*`), `/aws/vendedlogs/Pipelines/*`, AWS Batch's default container group `/aws/batch/job` (`infra/lib/helper/batchJobLogGroup.ts` names it) and `/aws/sagemaker/TrainingJobs`. A pipeline writing to a group outside the list still runs but its log source reads `denied` — reuse an existing casing or `/aws/vendedlogs/Pipelines/*`, or add the group to the configured list (templates and `DEFAULT_EXECUTION_LOG_READ_PREFIXES` together). `getConfig()` rejects `*`, `/`, `/aws/*` and anything outside `/aws/`.

10. **A VPC-attached resource changes the CIDR and IP planning.** A new or changed interface endpoint, Lambda VPC placement, AWS Batch/Amazon ECS/Amazon EKS compute environment (or its `maxvCpus`), Amazon EFS mount target, load balancer, OpenSearch domain or add-on placement changes how many addresses each subnet holds. In the same change, re-derive the figures and update the CIDR and IP planning in `documentation/docusaurus-site/docs/architecture/networking.md` ("CIDR and IP Address Planning") and the IP-address column of the Subnet Requirements table in `documentation/docusaurus-site/docs/deployment/configuration-reference.md`; a feature that needs no VPC is listed there under "Options That Need No VPC". Check that the smallest `vpcCidrRange` the document gives still synthesizes (with the default masks a /22 for isolated subnets only, a /21 with the private and public groups or 3 zones; the recommended masks /22, /24, /26 need a /20): `computeSubnetLayout()` in `lib/helper/vpcSubnetLayout.ts` gives the figures and `test/vpc/vpcSubnetLayout.test.ts` checks it against the real VPC builder. A change to a subnet mask default is a subnet replacement on every deployment and needs a migration path.

11. **`AWS::Glue::Database` takes `DatabaseInput.Name`, never `DatabaseName`.** GovCloud's older Glue resource schema rejects the top-level `DatabaseName`; use the L1 `CfnDatabase` with `databaseInput.name` in every partition. **Not yet validated in a deployment:** no VAMS stack uses this today; validate in GovCloud and EU Sovereign (a paired synth test or a deploy) before relying on it.

12. **No JSON log format for Lambda when `govCloud.enabled`.** GovCloud Lambda rejects the `LoggingConfig` JSON format; gate `loggingFormat: JSON` (or a log level that implies it) on `!config.app.govCloud.enabled`, which also covers EU Sovereign. **Not yet validated in a deployment:** no VAMS stack uses this today; validate in GovCloud and EU Sovereign (a paired synth test or a deploy) before relying on it.

13. **Schema or API availability is not proof of tag support.** A resource type can list `Tags` and still reject them in another partition (`AWS::Lambda::EventSourceMapping`, item 1). Find a paired synth test or a deployed precedent before relying on stack tags reaching a new resource type there.

### **Verifying a partition change**

Assert the restricted output **and** the commercial output — otherwise a correct tag strip is indistinguishable from a resource that was never emitted. Inspect the emitted nested template, not the construct tree, and prefer a Jest test over a one-off synth (see `infra/test/partition/eventSourceMappingGovCloudTags.test.ts`, which tags its test stack the way `core-stack.ts` does so the assertion is load-bearing rather than vacuous).

## 📖 **Best Practices Summary**

1. **Always** make features configurable through the config system
2. **Always** use feature switches for new functionality
3. **Always** follow nested stack patterns for modularity
4. **Always** validate configuration in getConfig()
5. **Always** use explicit stack dependencies
6. **Always** justify CDK Nag suppressions with detailed reasons
7. **Always** use KMS encryption from storage resources
8. **Always** use service helper for cross-stack resource access
9. **Always** write comprehensive tests
10. **Always** update documentation
11. **Always** match the surrounding comment density and style — describe **what** code is, not why it was added; never reference "upgrades", "new in vX", or the prompting change request in source comments (changelog narration belongs in `CHANGELOG.md` and the docs revision history, not in code)

## 🛠️ **Development Commands**

```bash
# Setup development environment
cd infra
npm install

# Configuration validation
npm run build

# CDK commands
npx cdk synth --all                    # Synthesize all stacks
npx cdk diff --all                     # Show differences
npx cdk deploy --all --require-approval never  # Deploy all stacks

# Testing
npm test                           # Run unit tests
npm run test:watch                 # Watch mode for tests

# Code quality
npm run lint                       # Lint TypeScript code
npm run format                     # Format code

# Generate endpoints (if needed)
npm run gen                        # Generate API endpoints
```

### **Platform-specific native bindings in the lockfile**

`esbuild` is a direct dependency of `infra/` because `NodejsFunction` bundling runs it at synth (e.g. the OpenSearch schema-deploy Lambda). npm records only the compiled binary matching the platform that generated the lockfile ([npm/cli#4828](https://github.com/npm/cli/issues/4828)), and a later `npm install` on a different platform does **not** add the missing one — a lockfile written on Windows leaves a Linux CI runner without `@esbuild/linux-x64`.

`infra/package.json` therefore declares the other platforms explicitly under `optionalDependencies` (`@esbuild/linux-x64`, `@esbuild/darwin-arm64`, `@esbuild/darwin-x64`). Each carries its own `os`/`cpu` constraints, so only the matching binary is installed.

**The versions are coupled to `esbuild` and no test catches drift.** When bumping it, re-pin these to the version `npm ls esbuild` reports, then confirm every platform is still recorded:

```bash
node -e "const l=require('./package-lock.json');Object.entries(l.packages).filter(([,v])=>v.os).forEach(([k,v])=>console.log(k,v.os))"
```

Expect `darwin`, `linux`, **and** `win32`. If one is missing, add it with `npm install --package-lock-only --save-optional <pkg>@<version>`; `npm install --force` and the `--os`/`--cpu` flags do **not** repair an already-pruned lockfile. `web/` needs the same treatment for rolldown and esbuild (see `.kiro/steering/WEB_DEVELOPMENT_WORKFLOW.md`).

## 🔧 **Troubleshooting Common Issues**

### **Configuration Errors**

```bash
# Error: Configuration validation failed
# Solution: Check config.json against ConfigPublic interface
# Verify all required fields are present and valid
```

### **Stack Dependency Issues**

```bash
# Error: Resource not found in cross-stack reference
# Solution: Ensure explicit dependencies are set
# Use addDependency() method
```

### **CDK Nag Failures**

```bash
# Error: CDK Nag security check failed
# Solution: Add justified suppressions or fix the security issue
# Review AWS Well-Architected Framework guidelines
```

### **Feature Switch Issues**

```bash
# Error: Feature not working despite being enabled
# Solution: Check feature switch logic in core stack
# Verify feature constant is added to enabledFeatures array
```

This workflow ensures that all VAMS CDK development follows established patterns and maintains the high quality standards of the codebase while supporting the complex multi-stack architecture and rich configuration system.

## 📋 **Recommended MCP Servers for CDK Development**

When following this CDK development workflow, leverage these MCP servers to enhance your development process:

### **Core Development Support**

1. **awslabs.core-mcp-server** - Use for initial prompt understanding and translating requirements into AWS expert guidance
2. **awslabs.cdk-mcp-server** - Essential for CDK best practices, construct patterns, CDK Nag rule explanations, and AWS Solutions Constructs discovery
3. **awslabs.aws-documentation-mcp-server** - Search and access AWS service documentation for implementation details

### **Infrastructure as Code**

4. **awslabs.terraform-mcp-server** - When comparing CDK patterns with Terraform or migrating infrastructure
5. **awslabs.cfn-mcp-server** - For direct CloudFormation resource management and template generation

### **Security and Compliance**

6. **ai3-security-expert** - Analyze CDK projects for security issues and AWS Well-Architected compliance
7. **awslabs.aws-pricing-mcp-server** - Analyze CDK projects for cost implications and generate cost reports

### **Documentation and Visualization**

8. **awslabs.code-doc-gen-mcp-server** - Generate comprehensive documentation from CDK code analysis
9. **awslabs.aws-diagram-mcp-server** - Create architecture diagrams to visualize CDK infrastructure designs

### **Development Tools**

10. **awslabs.git-repo-research-mcp-server** - Semantic search through CDK codebases and research existing patterns
11. **context7** - Access up-to-date CDK and AWS service documentation and examples

### **Specialized Services**

12. **awslabs.frontend-mcp-server** - When CDK modifications involve React web applications or frontend components
13. **awslabs.aws-location-mcp-server** - For CDK modifications involving AWS Location Services
14. **awslabs.amazon-sns-sqs-mcp-server** - When implementing messaging patterns in CDK

### **Usage Examples in CDK Development**

```bash
# Start CDK development with expert guidance
Use awslabs.core-mcp-server for prompt understanding

# Research CDK patterns and best practices
Use awslabs.cdk-mcp-server for construct patterns and CDK Nag guidance

# Analyze security implications
Use ai3-security-expert to review CDK code for security compliance

# Generate architecture diagrams
Use awslabs.aws-diagram-mcp-server to visualize infrastructure designs

# Research existing implementations
Use awslabs.git-repo-research-mcp-server to find similar patterns in codebases

# Document the implementation
Use awslabs.code-doc-gen-mcp-server to generate comprehensive documentation
```

This workflow document provides the foundation for consistent, secure, and maintainable CDK development within the VAMS ecosystem, enhanced by the appropriate MCP server tools.

### IAM role bundle (`vams-iam-role-bundle.json`, #2623, #2624)

With `app.iamRoleConfig.useCustomVamsStackRoles` on, `bin/infra.ts` also writes `cdk.out/vams-iam-role-bundle.json` next to AWS CDK's `iam-policy-report`. The report is CDK's file and VAMS does not change it; the bundle is the second, documented contract (schema v1, `documentation/docusaurus-site/docs/developer/iam-role-bundle-schema.md`) that an offline tool reads in preference to the report: every role with its status (`to-create`, `mapped`, `service-linked`) and mapped name, every `iam:PassRole` target with its construct path and mapped name, and every identity-policy statement with its `Resource` values evaluated against the synthesized resources. A value that cannot be evaluated (a generated physical name, a Batch queue or job definition ARN, a pseudo parameter, a DynamoDB index grant of a table with no index) is listed under `unresolved` with a kind and a reference. It is never widened to `*` and never left as token text.

`lib/helper/iamRoleBundle.ts` has two calls around `app.synth()`: `captureIamRoleBundle(app, config)` BEFORE it (CDK rewrites the role statements in place while it renders the report, and swaps cross-stack references for nested stack parameters, so the statements are copied and evaluated first), and `writeIamRoleBundle(assembly, bundle, app)` AFTER it (adds the roles CDK created during synthesis, such as the S3 auto-delete provider role, and writes the file). After synthesis, `writeIamRoleBundle` also reconciles the bundle with CDK's final role report: statements and roles CDK adds during synthesis (the S3 auto-delete provider role, the `DenyEniChangesByFunctionCode` statement of every VPC Lambda role) are merged in from the report, and a role or statement count that still differs makes the bundle `partial` with a reason. Every statement keeps one `resolved` entry with its effect, actions and conditions, even when no resource could be evaluated. With the switch off, the first call returns undefined and nothing else runs. The bundle never fails the synth: a problem gives `status: "partial"` with `partialReasons`. The output is deterministic (sorted keys, no timestamps) and carries no secret.

Rules: a construct that passes a VAMS-created role to another service with an `iam:PassRole` statement calls `recordPassedRole(grantee.role, passedRole)` beside the statement (`pipelineFunctions.ts`, `workflowFunctions.ts`, `edhWorkstationsFunctions.ts`), because an unmapped role's ARN names no role; the call changes no template and does nothing with the switch off. A `Lazy` that reads what an aspect sets (a rendered role name, a logical id) is `Lazy.uncachedAny` or `Lazy.uncachedString`: `captureIamRoleBundle` resolves the logical id of every element before the aspects run, and a cached `Lazy` keeps that first value, so the template would change with the switch on (`addAuthorizerInvokeRoleToDeployment` in `rest-api-gateway-construct.ts`). Breaking changes to the file bump `IAM_ROLE_BUNDLE_SCHEMA_VERSION`. Tests: `infra/test/security/iamRoleBundleBuilder.test.ts` (golden bundles on a small app), `infra/test/security/iamRoleBundleSynth.test.ts` (whole app, discovery then mapped, three partitions; the commercial and GovCloud templates of both steps equal a synth that skips the capture).

(Mirrors `infra/CLAUDE.md` "IAM role bundle".)
