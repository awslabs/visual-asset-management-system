# CDK Infrastructure Development

This guide covers development patterns for the VAMS AWS CDK infrastructure, including nested stack architecture, Lambda builder conventions, API route wiring, configuration management, and security patterns.

## Technology Stack

| Component             | Details                                 |
| --------------------- | --------------------------------------- |
| Framework             | AWS CDK v2 (TypeScript), `aws-cdk-lib`  |
| VAMS Version          | Defined in `config.ts` (`VAMS_VERSION`) |
| Node Lambda Runtime   | NODEJS_22_X                             |
| Python Lambda Runtime | PYTHON_3_12                             |
| Lambda Memory         | 5308 MB (all functions)                 |
| Lambda Timeout        | 15 minutes (all functions)              |

## Nested Stack Architecture

VAMS deploys as a root stack (`CoreVAMSStack`) with 10+ nested stacks. Understanding the dependency chain is essential for adding new resources.

### Dependency Chain

Each solid arrow is an explicit `addStackDependency()` call in `core-stack.ts`, drawn from the prerequisite stack to the stack that deploys after it; the arrows from the root mark the stacks that declare none, except LocationService, which declares its dependency on StaticWeb when the static web stack is built. See [Nested Stack Dependency Chain](../architecture/details.md#nested-stack-dependency-chain) for how the ordering is derived.

```mermaid
graph TD
    Core["CoreVAMSStack (root)"]
    VPC["VPCBuilder (conditional)"]
    Layers["LambdaLayers"]
    Storage["StorageResourcesBuilder"]
    Names["ResourceNamesBuilder"]
    Auth["AuthBuilder"]
    Api["ApiBuilder"]
    Api2["ApiBuilder2"]
    Api3["ApiBuilder3"]
    Search["SearchBuilder"]
    Pipeline["PipelineBuilder"]
    Addon["AddonBuilder"]
    Rest["RestApi"]
    Web["StaticWeb (conditional)"]
    Location["LocationService (conditional)"]
    Feature["CustomFeatureEnabledConfig"]

    Core --> VPC
    Core --> Layers
    Core --> Storage
    Core --> Location
    Core --> Feature
    Storage --> Names
    Storage --> Auth
    Names --> Auth
    Storage --> Api
    Names --> Api
    Storage --> Api2
    Names --> Api2
    Storage --> Api3
    Names --> Api3
    Api --> Api2
    Storage --> Search
    Names --> Search
    Storage --> Pipeline
    Api2 --> Pipeline
    Storage --> Addon
    Names --> Addon
    Api2 --> Addon
    Storage --> Rest
    Auth --> Rest
    Api --> Rest
    Api2 --> Rest
    Api3 --> Rest
    Search --> Rest
    Addon --> Rest
    Storage --> Web
    Rest --> Web
    Auth --> Web
    Web --> Location
```

### Key Nested Stacks

| Stack                   | File                                                             | Purpose                                                                                                                                                                                                        |
| ----------------------- | ---------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| VPCBuilder              | `nestedStacks/vpc/vpcBuilder-nestedStack.ts`                     | VPC, subnets, VPC endpoints                                                                                                                                                                                    |
| StorageResourcesBuilder | `nestedStacks/storage/storageBuilder-nestedStack.ts`             | Amazon DynamoDB tables, Amazon S3, Amazon SNS, Amazon SQS, Amazon EventBridge, AWS KMS                                                                                                                         |
| ResourceNamesBuilder    | `nestedStacks/resourceNames/resourceNamesBuilder-nestedStack.ts` | AWS Systems Manager Parameter Store parameters that publish resource names                                                                                                                                     |
| AuthBuilder             | `nestedStacks/auth/authBuilder-nestedStack.ts`                   | Amazon Cognito, SAML, external OAuth                                                                                                                                                                           |
| ApiBuilder              | `nestedStacks/apiLambda/apiBuilder-nestedStack.ts`               | Primary API routes and Lambda wiring                                                                                                                                                                           |
| ApiBuilder2             | `nestedStacks/apiLambda/apiBuilder2-nestedStack.ts`              | Secondary API routes and Lambda wiring                                                                                                                                                                         |
| ApiBuilder3             | `nestedStacks/apiLambda/apiBuilder3-nestedStack.ts`              | Third API stack: audit log search and the run-time bucket registration routes (own template size budget; built when `app.auditLogging.search.enabled` or `app.assetBuckets.runtimeRegistration.enabled` is on) |
| RestApi                 | `nestedStacks/apiLambda/api-nestedStack.ts`                      | Amazon API Gateway REST API and Lambda authorizer, built from the route registry                                                                                                                               |
| StaticWeb               | `nestedStacks/staticWebApp/staticWebBuilder-nestedStack.ts`      | Amazon S3 + Amazon CloudFront or ALB hosting                                                                                                                                                                   |
| PipelineBuilder         | `nestedStacks/pipelines/pipelineBuilder-nestedStack.ts`          | Processing pipeline orchestrator                                                                                                                                                                               |

**Resource-name keys.** Core keys are declared in `common/resourceParamKeys.ts` (`RESOURCE_PARAM_KEYS`) and published by ResourceNamesBuilder, except the names of resources built after it: those stacks publish theirs with `publishLateCoreResourceName()` (`nestedStacks/resourceNames/lateCoreResourceNames.ts`), such as the OpenSearch endpoint and index names, the web URL and the map API key ARN, whose backend mirror is `backend/backend/common/deployTimeValues.py`. The add-on and custom lanes declare theirs in `common/addonResourceParamKeys.ts` (`ADDON_RESOURCE_PARAM_KEYS`) and `common/customResourceParamKeys.ts` (`CUSTOM_RESOURCE_PARAM_KEYS`), both shipped empty. The stack that creates the resource publishes the key with `publishAddonResourceName()` (`nestedStacks/addon/addonStackHelpers.ts`) or `publishCustomResourceName()` (`nestedStacks/custom/customStackHelpers.ts`). Both helpers fail synthesis on a key equal to a core key or to one the other lane declares. Each lane's keys are mirrored in a backend file (`backend/backend/common/addonResourceNames.py`, `backend/backend/custom/customResourceNames.py`), and `test/storage/resourceNamesMirror.test.ts` compares each pair.

### Cross-Stack Shared Interfaces

The `storageResources` interface (defined in `storageBuilder-nestedStack.ts`) is the primary shared interface. It exposes 20+ Amazon DynamoDB tables, Amazon S3 buckets, Amazon SNS topics, Amazon SQS queues, AWS KMS keys, and Amazon CloudWatch audit log groups to all downstream stacks.

A top-level Amazon EventBridge orchestration bus is also exposed through `storageResources.eventBridge`. Downstream stacks reference `eventBridge.orchestrationBus` to publish events and `eventBridge.eventSourcePrefix` for the deployment-unique source prefix to put on those events. The bus is the central hub for event-driven VAMS features; a starter rule routes all events from the deployment's sources to a dedicated Amazon CloudWatch log group (`eventBridge.orchestrationBusAuditLogGroup`). The events VAMS itself puts on the bus are `asset.file.uploaded` (file uploads, consumed by the workflow trigger dispatcher; its detail is `{"Records": [<S3 record>, ...], "ASSET_BUCKET_NAME", "ASSET_BUCKET_PREFIX"}`, and each record bucket sync attributed also carries an optional `vamsBinding` with `databaseId`, `assetId`, `bucketId`, `relativePath` and `resolvedBy`), `pipeline.execution.register` (a pipeline reporting its sub-processes and logs) and `workflow.execution.completed` (a workflow execution reaching a terminal status, consumed by the compliance workflow callback); the contracts of the latter two are documented in the [workflow execution data model](workflow-execution-data-model-handoff.md#sub-process-registration).

## Lambda Builder Pattern

All Lambda builder files in `lib/lambdaBuilder/` follow a strict, consistent pattern. There are approximately 18 builder files containing 40+ function builders.

### Standard Function Signature

```typescript
export function buildSomeFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
```

### Standard Lambda Configuration

```typescript
const name = "functionName";
const fun = new lambda.Function(scope, name, {
    code: lambda.Code.fromAsset(path.join(__dirname, "../../../backend/backend")),
    handler: `handlers.{category}.${name}.lambda_handler`,
    runtime: LAMBDA_PYTHON_RUNTIME,
    layers: [lambdaCommonBaseLayer],
    timeout: Duration.minutes(15),
    memorySize: Config.LAMBDA_MEMORY_SIZE,
    vpc:
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? vpc
            : undefined,
    vpcSubnets:
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? { subnets: subnets }
            : undefined,
    environment: {
        MY_TABLE_NAME: storageResources.dynamo.myTable.tableName,
    },
});
```

### Four Required Security Calls

Every Lambda builder function must include all four security calls after creating the function:

```typescript
// 1. KMS permissions (if encryption enabled)
kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);

// 2. Auth table access + audit log setup
setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);

// 3. Global environment variables (Cognito auth flag)
globalLambdaEnvironmentsAndPermissions(fun, config);

// 4. CDK Nag suppression for S3 grant patterns
suppressCdkNagErrorsByGrantReadWrite(scope);
```

:::warning[All Four Calls Required]
Missing `setupSecurityAndLoggingEnvironmentAndPermissions` breaks authorization checking in Lambda handlers. Missing `kmsKeyLambdaPermissionAddToResourcePolicy` causes access denied errors when AWS KMS encryption is enabled. Always include all four calls.
:::

### What the Security Helpers Do

| Helper                                             | Actions                                                                                                                                                                              |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `kmsKeyLambdaPermissionAddToResourcePolicy`        | Grants AWS KMS Decrypt, Encrypt, GenerateDataKey, ReEncrypt, ListKeys, CreateGrant, ListAliases                                                                                      |
| `setupSecurityAndLoggingEnvironmentAndPermissions` | Adds env vars for auth tables and 9 audit log groups. Grants DynamoDB read on auth, constraints, userRoles, roles tables. Grants Amazon CloudWatch PutLogEvents on audit log groups. |
| `globalLambdaEnvironmentsAndPermissions`           | Injects `VAMS_RESOURCE_PARAM_PREFIX` and grants AWS Systems Manager parameter read access for resource-name resolution                                                               |
| `suppressCdkNagErrorsByGrantReadWrite`             | Suppresses AwsSolutions-IAM5 for Amazon S3 and resource wildcards, on the IAM policies under the scope                                                                               |
| `addIamNagSuppressions`                            | Adds AwsSolutions-IAM4 and AwsSolutions-IAM5 suppressions to the IAM roles and policies under a scope that each rule checks, and to no other resource. Throws on any other rule ID   |

## API Route Wiring

Routes are wired with the `attachFunctionToApi` helper (`lib/nestedStacks/apiLambda/apiRouteRegistry.ts`) from the nested stack that builds the route's Lambda function. Add new core routes in `apiBuilder2-nestedStack.ts` (a template size guard, `infra/test/api/nestedTemplateSizeGuard.test.ts`, fails when an API stack nears the 1,000,000 byte CloudFormation limit, and then new functions go in `apiBuilder3-nestedStack.ts`); use `apiBuilder-nestedStack.ts` only when the function must share a function instance defined there.

### Attaching a Function to Amazon API Gateway

```typescript
// Build the function
const myFunction = buildMyNewFunction(
    this,
    lambdaCommonBaseLayer,
    storageResources,
    config,
    vpc,
    subnets
);

// Wire to API Gateway -- one call per route
attachFunctionToApi(this, myFunction, {
    routePath: "/my-resource/{resourceId}",
    method: apigateway.HttpMethod.GET,
    registry: registry,
});
attachFunctionToApi(this, myFunction, {
    routePath: "/my-resource",
    method: apigateway.HttpMethod.POST,
    registry: registry,
});
```

The `attachFunctionToApi` helper records a route descriptor (path, method, Lambda function, and allow-anonymous flag) in the cross-stack `RouteRegistry` and creates no API resource itself. The `RestApi` nested stack deploys after every stack that registers routes, and its `RestApiGatewayConstruct` (`lib/nestedStacks/apiLambda/constructs/rest-api-gateway-construct.ts`):

1. Registers the anonymous `/api/amplify-config` and `/api/version` routes with `registry.register(` directly
2. Renders every registered route into one OpenAPI definition on an Amazon API Gateway `SpecRestApi`
3. Adds one `lambda:InvokeFunction` permission for the Amazon API Gateway service principal per registered function

### Route Conventions

Routes use RESTful conventions with path parameters:

```
GET    /database/{databaseId}/assets              # List assets
GET    /database/{databaseId}/assets/{assetId}     # Get single asset
POST   /database/{databaseId}/assets               # Create asset
PUT    /database/{databaseId}/assets/{assetId}      # Update asset
DELETE /database/{databaseId}/assets/{assetId}      # Delete asset
```

Unauthenticated paths (`VamsAnonymousAuthorizer`: IP check only, no token): `/api/amplify-config`, `/api/version`.

## Configuration System

### Resolution Order

Most values come from `config/config.json`, with defaults `getConfig()` fills in for absent keys. A few can also come from CDK context (`-c key=value`) or environment variables, and the order differs by value: context, then `config.json`, then the environment for `env.account`, `env.region`, `app.baseStackName` and the two timeouts; context, then the environment, then `config.json` for the admin and default role settings; and the first source that is true for `resolveConfigBool` booleans such as `useWaf`. The [configuration reference](../deployment/configuration-reference.md) lists each one.

The entry point `bin/infra.ts` calls `Config.getConfig(app)` then `Service.SetConfig(config)`.

### Key Constants

| Constant                | Value                                     |
| ----------------------- | ----------------------------------------- |
| `VAMS_VERSION`          | Current release version (see `config.ts`) |
| `LAMBDA_PYTHON_RUNTIME` | `Runtime.PYTHON_3_12`                     |
| `LAMBDA_NODE_RUNTIME`   | `Runtime.NODEJS_22_X`                     |
| `LAMBDA_MEMORY_SIZE`    | `5308`                                    |

### Adding a New Configuration Property

Adding a new config property requires three steps:

```typescript
// 1. Add to ConfigPublic interface in config/config.ts
app: {
    myNewFeature: {
        enabled: boolean;
        someOption: string;
    }
}

// 2. Add backward-compatibility check in getConfig()
if (config.app.myNewFeature == undefined) {
    config.app.myNewFeature = {
        enabled: false,
        someOption: "",
    };
}

// 3. Add validation if constraints exist
if (config.app.myNewFeature.enabled && !config.app.myNewFeature.someOption) {
    throw new Error("Configuration Error: myNewFeature requires someOption when enabled");
}
```

Also update all three template files: `config.template.commercial.json`, `config.template.govcloud.json`, and `config.template.eusovereign.json`.

### GPU instance types by Region

`GPU_FAMILIES_OFFERED_BY_REGION` in `infra/config/config.ts` lists the GPU instance families (the part of a type name before the dot, such as `g6e`) that each Region offers. `getConfig()` checks every GPU compute environment's `instanceTypes` against it, and VAMS's own default lists drop the types a Region does not offer. A Region missing from the table is not checked. To update the table when AWS adds a family to a Region, or to add a Region:

1. In each Region, read the offered G and P types with credentials for that partition:

    ```bash
    aws ec2 describe-instance-type-offerings --region <region> --location-type region \
        --filters Name=instance-type,Values=g*,p* --query 'InstanceTypeOfferings[].InstanceType' --output text
    ```

2. Write the sorted families into the Region's entry, and the read date and source into the comment above the table. For the AWS European Sovereign Cloud, use the Amazon EC2 instance types by Region page if you have no credentials there.
3. Check that each Region that offers a family offers every size the shipped lists name (the templates' `instanceTypes`, `DEFAULT_ISAAC_LAB_INSTANCE_TYPES`, `DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES` and `DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES`). The table records families, so a Region that offers only some sizes of a family needs the list changed, not the table.
4. Copy the table into `GPU_FAMILIES_OFFERED_BY_REGION` in `documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts` and into the expected table in `infra/test/config/gpuPipelinePartitionOffering.test.ts`, then run that test.

A family added to `DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES` or `RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES` also needs its CUDA compute capability in `SPLAT_TOOLBOX_GPU_COMPUTE_CAPABILITY` (`infra/config/config.ts`). The Gaussian splat toolbox image compiles its CUDA code for those capabilities only, and the synthesis fails for a family that table does not list.

## Service Helper

The service helper provides partition-aware ARN and endpoint generation. It supports the `aws` (commercial), `aws-us-gov` (GovCloud), `aws-eusc` (European Sovereign Cloud), `aws-cn` (China), and `aws-iso` (isolated) partitions.

### Initialization

```typescript
// In bin/infra.ts -- MUST be called before any Service() usage
const config = Config.getConfig(app);
Service.SetConfig(config);
```

### Usage

```typescript
import { Service, Partition } from "../helper/service-helper";

// Partition-aware endpoint
Service("S3").Endpoint;

// Partition-aware ARN
Service("DYNAMODB").ARN("table/myTable");

// IAM principal
Service("LAMBDA").Principal;

// Current partition string
Partition(); // "aws", "aws-us-gov", etc.
```

:::warning[Never Hardcode Partitions]
Never use `arn:aws:` in resource ARNs. This breaks deployments in AWS GovCloud (`arn:aws-us-gov`) and other partitions. Always use the `Service()` helper or `Partition()` for partition-aware values.
:::

## AWS GovCloud Considerations

When `config.app.govCloud.enabled` is `true`, several constraints apply.

### Required Configuration

| Setting                      | Required Value | Reason                                |
| ---------------------------- | -------------- | ------------------------------------- |
| `useGlobalVpc.enabled`       | `true`         | VPC required for GovCloud             |
| `useCloudFront.enabled`      | `false`        | Amazon CloudFront not available       |
| `useLocationService.enabled` | `false`        | Amazon Location Service not available |

### GovCloud-Specific Behavior

-   `config.app.useFips` (on in the GovCloud template) adds the AWS KMS FIPS interface VPC endpoint; VAMS service calls use the standard endpoints either way
-   `AwsSolutions-COG3` CDK Nag rule suppressed (AdvancedSecurityMode not available)
-   ALB deployment replaces Amazon CloudFront for static web hosting
-   VPC endpoints are conditional on feature flags
-   `useGlobalVpc.useForAllLambdas` is `false` in the GovCloud and AWS European Sovereign Cloud templates, so only the AWS Lambda functions that require the VPC run inside it. Set it to `true` to place all VAMS Lambda functions inside the VPC when stricter network isolation is needed or the Lambda functions must reach specific VPC network components.

## CDK Nag Compliance

CDK Nag is always enabled with AWS Solutions checks. Every new resource must pass these checks or have justified suppressions.

### Adding Suppressions

Every CDK Nag suppression requires a detailed justification. Add an IAM suppression (AwsSolutions-IAM4 or AwsSolutions-IAM5) with `addIamNagSuppressions` from `lib/helper/security.ts`. It writes the suppression only on the function's role and policies, the resources those rules check:

```typescript
import { addIamNagSuppressions } from "../helper/security";

addIamNagSuppressions(myFunction, [
    {
        id: "AwsSolutions-IAM5",
        reason: "Index ARNs of one named table: a table grant covers its global secondary indexes.",
        appliesTo: [{ regex: "/^Resource::<.*Table.*\\.Arn>/index/\\*$/g" }],
    },
]);
```

Suppress any other rule with `NagSuppressions.addResourceSuppressions` on the resource the finding names:

```typescript
import { NagSuppressions } from "cdk-nag";

NagSuppressions.addResourceSuppressions(deadLetterQueue, [
    {
        id: "AwsSolutions-SQS3",
        reason: "This queue is the dead-letter queue of the processing queue, so it ends that queue's redrive chain.",
    },
]);
```

Do not add an IAM suppression with `NagSuppressions.addResourceSuppressions(scope, [...], true)`. The `true` (apply to children) copies it onto every resource under the scope, such as the function itself, its security group and its permissions. CDK Nag never reads it there, and each copy counts toward the 1,000,000-byte CloudFormation template limit of the nested stack.

:::warning[Suppressions Require Justification]
Never add a suppression with a generic reason like "Suppressed" or "Not applicable". Explain why the suppression is acceptable in the VAMS security context.
:::

### Common Suppressions

| Rule                | Typical Reason                                                        |
| ------------------- | --------------------------------------------------------------------- |
| `AwsSolutions-IAM5` | Amazon S3 `grantRead`/`grantReadWrite` generates IAM wildcard actions |
| `AwsSolutions-IAM4` | AWS managed policies used for Lambda execution roles                  |
| `AwsSolutions-COG3` | Cognito AdvancedSecurityMode not available in GovCloud                |

## Feature Flags

Feature flags are defined in `common/vamsAppFeatures.ts`:

```typescript
enum VAMS_APP_FEATURES {
    GOVCLOUD,
    ALLOWUNSAFEEVAL,
    LOCATIONSERVICES,
    ALBDEPLOY,
    CLOUDFRONTDEPLOY,
    NOOPENSEARCH,
    AUTHPROVIDER_COGNITO,
    AUTHPROVIDER_COGNITO_SAML,
    AUTHPROVIDER_COGNITO_OIDC,
    AUTHPROVIDER_EXTERNALOAUTHIDP,
    DEADLINECLOUD_PIPELINES,
    VECTORSEARCH,
    ZIPDOWNLOADS,
    AUDITLOGSEARCH,
    RUNTIMEBUCKETS,
    UPLOADSESSIONS,
}

// common/addonAppFeatures.ts
enum ADDON_APP_FEATURES {
    PHYSNA_ADDON,
    MIRIS_ADDON,
    MIRIS_UPLOAD,
}
```

Features are tracked in the `enabledFeatures` array on `CoreVAMSStack` and persisted to Amazon DynamoDB by `CustomFeatureEnabledConfigNestedStack`. The frontend reads these from `/api/secure-config` at runtime. Core switches are in `common/vamsAppFeatures.ts` and are pushed by `core-stack.ts`. Add-on switches are in `common/addonAppFeatures.ts` and are returned by `AddonBuilderNestedStack.enabledFeatures`. A fork's switches are in `common/customAppFeatures.ts` and are returned by its `buildCustomResources()`. `core-stack.ts` publishes all three lists. A value may appear in only one of the three enums (`test/addon/appFeatureLanes.test.ts`), and the add-on and custom stacks fail synthesis when they return a value from another lane. The CLI mirrors the lanes in `vamscli/constants.py`, `vamscli/addon_constants.py` (re-exported from `constants.py`) and `vamscli/custom_constants.py`.

### Resources that follow a switch: the upload sessions example

`app.uploadSessions.enabled` gates `UPLOADSESSIONS`, the session file-item table, its queues and its alarms (`storageResources.uploadSessions`, built in `storageBuilder-nestedStack.ts`). When a configuration turns such a switch off on a deployed stack:

-   A table has a retain policy, so CloudFormation **orphans** it: the table and its data stay in the account and leave the stack.
-   Queues, alarms, resource-name parameters and the feature switch are **deleted**, and messages in the queues are lost.
-   Turning the switch on again creates a **new, empty, differently named** table. The orphaned table is not adopted.

Say this in the configuration reference for any switch that gates a table, and do not build a feature that assumes data survives an off and on cycle.

### Adding a New Feature Flag

1. Add the constant to `VAMS_APP_FEATURES` enum in `common/vamsAppFeatures.ts` (an add-on's to `ADDON_APP_FEATURES` in `common/addonAppFeatures.ts`), and the matching `FEATURE_*` constant to the CLI file of the same lane
2. Add the config option in `ConfigPublic` interface in `config/config.ts`
3. Push to `enabledFeatures` array in `core-stack.ts` when the feature is enabled
4. Gate frontend UI with feature check on `config.featuresEnabled`

## Adding New Resources

### Adding a New Lambda Function

1. Create the builder function in `lib/lambdaBuilder/{domain}Functions.ts`
2. Follow the standard pattern with all four security calls
3. Grant Amazon DynamoDB table permissions (`grantReadData` or `grantReadWriteData`)
4. Wire to Amazon API Gateway using `attachFunctionToApi()`, in `apiBuilder2-nestedStack.ts` for a new core route

### Adding a New Amazon DynamoDB Table

1. Add the table to `storageResources` interface in `storageBuilder-nestedStack.ts`
2. Create the table in `storageResourcesBuilder()` with AWS KMS encryption if enabled
3. Apply `RemovalPolicy.DESTROY`
4. Update Lambda builders to pass the table name as an environment variable
5. Grant appropriate permissions in Lambda builders

### Adding a New Nested Stack

1. Create `lib/nestedStacks/{name}/{name}Builder-nestedStack.ts` extending `NestedStack`
2. Accept `config`, `storageResources`, and other shared resources as constructor parameters
3. Instantiate in `core-stack.ts` with `addDependency(storageResourcesNestedStack)`
4. Export resources needed by other stacks via public properties

:::info[Explicit Dependencies]
Always use `nestedStack.addDependency(otherStack)` when one nested stack depends on another. Implicit ordering through resource references alone is not sufficient.
:::

## Anti-Patterns

| Anti-Pattern                                 | Correct Approach                                               |
| -------------------------------------------- | -------------------------------------------------------------- |
| Hardcode `arn:aws:` in ARNs                  | Use `Service()` or `Partition()`                               |
| Skip any of the 4 security calls             | Include all four in every Lambda builder                       |
| Forget VPC conditional on Lambda             | Always check `useGlobalVpc.enabled && useForAllLambdas`        |
| Hardcode Lambda runtime or memory            | Use `LAMBDA_PYTHON_RUNTIME` and `Config.LAMBDA_MEMORY_SIZE`    |
| Add config without backward compat           | Add `undefined` check in `getConfig()`                         |
| Forget to call `Service.SetConfig()`         | Must be called in `bin/infra.ts` before any `Service()` usage  |
| Create resources without CDK Nag review      | Add justified suppressions as needed                           |
| Ignore GovCloud constraints                  | Check feature flags before using CloudFront, Location Service  |
| Use `grantReadWrite` without Nag suppression | Always pair with `suppressCdkNagErrorsByGrantReadWrite(scope)` |

## Key Files Reference

| Purpose              | File                                                     |
| -------------------- | -------------------------------------------------------- |
| CDK entry point      | `bin/infra.ts`                                           |
| Config and constants | `config/config.ts`                                       |
| Root stack           | `lib/core-stack.ts`                                      |
| Storage resources    | `lib/nestedStacks/storage/storageBuilder-nestedStack.ts` |
| API routes           | `lib/nestedStacks/apiLambda/apiBuilder-nestedStack.ts`   |
| Security helpers     | `lib/helper/security.ts`                                 |
| Service helper       | `lib/helper/service-helper.ts`                           |
| Feature flags        | `common/vamsAppFeatures.ts`                              |

## Next Steps

-   [Backend Development](backend.md) -- Lambda handler patterns that consume CDK-provisioned resources
-   [Frontend Development](frontend.md) -- How the frontend reads configuration and feature flags
-   [Local Development Setup](setup.md) -- CDK synthesis and deployment commands
-   [Extending VAMS in a Fork](customizing-vams.md) -- Adding CDK resources, routes and resource names in the custom nested stack
