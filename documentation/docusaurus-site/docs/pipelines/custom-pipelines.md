# Building custom pipelines

VAMS provides a flexible pipeline framework that supports four execution types for processing 3D assets: AWS Lambda, Amazon Simple Queue Service (Amazon SQS), Amazon EventBridge, and AWS Deadline Cloud. This guide covers the architecture patterns, development workflow, and conventions for building custom pipelines.

## Pipeline execution types

VAMS supports four pipeline execution types. Each type determines how the pipeline receives work and reports completion.

| Execution type    | Transport                | Sync/Async | Best for                                                            |
| ----------------- | ------------------------ | ---------- | ------------------------------------------------------------------- |
| **Lambda**        | AWS Lambda invoke        | Both       | Quick processing tasks, internal pipelines, container orchestration |
| **SQS**           | Amazon SQS message       | Async only | External systems that poll for work, fan-out patterns               |
| **EventBridge**   | Amazon EventBridge event | Async only | Loosely coupled integrations, cross-account pipelines               |
| **DeadlineCloud** | AWS Deadline Cloud job   | Async only | Render-farm and batch job submission (callback always required)     |

:::warning[Execution targets are shape-validated only, and pipeline authoring is administrator-equivalent]
VAMS validates the form of the target a pipeline names -- an AWS Lambda function ARN or function name, an Amazon SQS queue URL, an Amazon EventBridge bus ARN -- and does not check that the resource exists or that it belongs to the deployment. IAM is the boundary. The shared VAMS workflow role that the generated AWS Step Functions state machines assume allows `lambda:InvokeFunction` and `sqs:SendMessage` on functions and queues in the deployment's own account and Region whose names contain the top-level `name` configuration value (default `vams`), plus Lambda functions matching `vams-*`, and `events:PutEvents` on event buses matching the same name pattern together with the account's `default` bus. A target outside those patterns is accepted when the pipeline is saved and the execution fails at invoke time with an access-denied error. A deployment may also allow exact cross-account targets by listing them in `app.pipelines.externalPipelineBridges[].invokeTargets`; those ARNs are added to the role verbatim (see [Externally owned pipelines](#externally-owned-pipelines-bridge-pattern)). Treat creating and updating pipelines as an administrator-equivalent capability and grant those routes only to roles trusted with that reach -- see [Pipeline permissions](../concepts/pipelines-and-workflows.md#pipeline-permissions).
:::

### Naming rule for pipelines outside the deployment

A workflow can invoke a pipeline that VAMS did not create only when the target name passes the shared workflow role's allow-list. The pipeline is saved either way, and a target that fails the rule is refused at run time with an access-denied error.

| Execution type | Target                              | Allowed when                                                                                                                                                                          |
| -------------- | ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Lambda`       | Function name or ARN                | The function is in the deployment's account and Region and its name contains the top-level `name` configuration value (default `vams`), or starts with `vams-`.                       |
| `SQS`          | Queue in the deployment's account   | The queue name contains the top-level `name` configuration value (default `vams`).                                                                                                    |
| `EventBridge`  | Event bus                           | The bus name contains the top-level `name` configuration value, or the target is the account's `default` bus.                                                                         |
| Any            | Resource that does not match a rule | List its exact ARN in `app.pipelines.externalPipelineBridges[].invokeTargets` (see [Externally owned pipelines](#externally-owned-pipelines-bridge-pattern)), or rename the resource. |

:::tip[Job tags]
The VAMS-deployed pipelines tag every AWS Batch job and Amazon ECS task they start with `vams:stackname` and `vams:pipeline`, ahead of tag-scoped job permissions in a later release. A custom pipeline that starts its own jobs may use the same tags. See [Job tags](overview.md#job-tags).
:::

### Synchronous vs. asynchronous execution

-   **Synchronous (Lambda only)** -- The VAMS workflow invokes the Lambda function and waits for a response. Suitable for operations that complete within the Lambda timeout (15 minutes).
-   **Asynchronous (all other types)** -- The VAMS workflow sends work and waits for a callback via an AWS Step Functions task token. The pipeline must call `SendTaskSuccess` or `SendTaskFailure` when processing is complete. Set `waitForCallback` to `"Enabled"` when registering the pipeline.

```mermaid
flowchart TD
    subgraph "Synchronous (Lambda)"
        A1[VAMS Workflow] -->|Invoke| B1[Lambda Handler]
        B1 -->|Response| A1
    end

    subgraph "Asynchronous (Lambda/SQS/EventBridge)"
        A2[VAMS Workflow] -->|Send + TaskToken| B2[Lambda / SQS / EventBridge]
        B2 --> C2[Processing...]
        C2 -->|SendTaskSuccess| A2
    end
```

## Creating a Lambda pipeline

The most common pipeline type uses AWS Lambda for orchestration with AWS Batch or Amazon ECS for heavy compute. Follow these steps to create a new pipeline.

:::tip[An AI coding agent can scaffold these steps for you]
The steps below touch several components at once — handler code, a CDK nested stack, Lambda builders, the configuration interface and all three configuration templates, the pipeline builder, and the VPC endpoint conditions. Missing one of the later steps typically surfaces at deployment rather than at `cdk synth`, which makes it an expensive place to work by hand.

If you are developing in a clone of this repository with [Claude Code](../developer/agentic-development.md), the **`/add-pipeline`** slash command scaffolds that set of files and wires the registration points, following the same conventions this page describes. It is also the quickest way to wrap an **existing** processing service as a VAMS pipeline, since the work is mostly the `vamsExecute` and `constructPipeline` handlers described below rather than the service itself. If your integration additionally needs a new VAMS API route — uncommon, but it happens when a pipeline is driven by something other than a workflow — **`/add-api-endpoint`** covers that separate set of files.

The command scaffolds; it does not decide. You still own the output path conventions, the `assetId` threading, and the input contract described in the rest of this page, and the generated code is a starting point to review rather than a finished pipeline. See [Agentic development](../developer/agentic-development.md#claude-code-slash-commands) for the full list of available commands, and note they are repository-local development aids — they are not part of a deployed VAMS instance.
:::

### Step 1: Create the pipeline handler code

Create a directory under `backendPipelines/` for your pipeline:

```
backendPipelines/
  yourCategory/
    yourPipeline/
      lambda/
        __init__.py
        vamsExecuteYourPipeline.py    # VAMS entry point
        openPipeline.py               # Starts Step Functions
        constructPipeline.py          # Builds pipeline definition
        pipelineEnd.py                # Cleanup and callback
        manifestHelper.py             # Resolves the manifest (copy from an existing pipeline)
        customLogging/                # Required in every pipeline lambda/ directory
          __init__.py
          logger.py
      vamsSchema/                     # Registration bundle
        pipeline.json
        workflow.json
        templates/
      container/                      # Optional: container code
        Dockerfile
        __main__.py
        requirements.txt
```

The `customLogging/` package and `manifestHelper.py` are copied into each pipeline's `lambda/`
directory — copy both from an existing pipeline, for example
`backendPipelines/3dRecon/splatToolbox/lambda/`. Without the local `customLogging/` package the Lambda
function fails at import with `No module named 'customLogging'`.

#### vamsExecute Lambda

This is the entry point that VAMS calls. It receives the workflow payload and forwards it to the internal `openPipeline` Lambda.

```python
import os
import boto3
import json
import manifestHelper
from customLogging.logger import safeLogger

OPEN_PIPELINE_FUNCTION_NAME = os.environ["OPEN_PIPELINE_FUNCTION_NAME"]
logger = safeLogger(service="VamsExecuteYourPipeline")
lambda_client = boto3.client("lambda")
s3_client = boto3.client("s3")

def lambda_handler(event, context):
    # The workflow payload carries the identity fields plus the manifest location.
    data = json.loads(event["body"]) if isinstance(event.get("body"), str) else event["body"]

    # Task token is required for async pipelines
    external_task_token = data.get("TaskToken")
    if not external_task_token:
        raise Exception("TaskToken not found in pipeline input")

    # Input files, output locations, and asset identity all come from the manifest.
    resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)

    # Forward all S3 paths -- never hardcode empty strings
    message_payload = {
        "inputS3AssetFilePath": resolved["inputS3AssetFilePath"],
        "outputS3AssetFilesPath": resolved["outputS3AssetFilesPath"],
        "outputS3AssetPreviewPath": resolved["outputS3AssetPreviewPath"],
        "outputS3AssetMetadataPath": resolved["outputS3AssetMetadataPath"],
        "inputOutputS3AssetAuxiliaryFilesPath": resolved["inputOutputS3AssetAuxiliaryFilesPath"],
        "assetId": resolved["assetId"],
        "databaseId": resolved["databaseId"],
        "inputMetadataS3Location": resolved["inputMetadataS3Location"],
        "inputConfigurationS3Location": resolved["inputConfigurationS3Location"],
        "sfnExternalTaskToken": external_task_token,
    }

    lambda_response = lambda_client.invoke(
        FunctionName=OPEN_PIPELINE_FUNCTION_NAME,
        InvocationType="RequestResponse",
        Payload=json.dumps(message_payload).encode("utf-8"),
    )

    # Check both results: the invoke status, and FunctionError for a function that raised.
    if lambda_response.get("StatusCode") != 200:
        raise Exception("Invoke Open Pipeline Lambda Failed.")
    if lambda_response.get("FunctionError"):
        raise Exception(
            "Invoke Open Pipeline Lambda Failed: " + str(lambda_response.get("FunctionError"))
        )

    return {"statusCode": 200, "body": "Success"}
```

:::warning[A raised invoke still returns `StatusCode` 200]
`RequestResponse` reports a function that raised in `FunctionError`, not in `StatusCode` -- the status
describes the invocation, not the outcome. A `StatusCode`-only check therefore reads a failed launch as a
successful one, so nothing reports against the task token and the workflow's task stays `RUNNING` until
`taskTimeout`. Raise on either result and let the handler's `except` block send the callback -- see
[Every failure route reports the token](#every-failure-route-reports-the-token).
:::

:::warning[Resolve inputs from the manifest, then pass every output path through]
The payload does **not** contain `inputS3AssetFilePath` or the output paths -- resolve them from the
manifest with `manifestHelper.resolve_pipeline_inputs()`. Then forward all of them
(`outputS3AssetFilesPath`, `outputS3AssetPreviewPath`, `outputS3AssetMetadataPath`,
`inputOutputS3AssetAuxiliaryFilesPath`) to `constructPipeline`, and never hardcode empty strings: the
workflow's process-output step relies on finding files at those locations. See
[The pipeline input contract](#the-pipeline-input-contract).
:::

#### constructPipeline Lambda

Builds the pipeline definition that tells the container what to process and where to write output.

```python
import json
import os

def lambda_handler(event, context):
    input_uri = event["inputS3AssetFilePath"]
    output_uri = event["outputS3AssetFilesPath"]
    auxiliary_uri = event["inputOutputS3AssetAuxiliaryFilesPath"]

    input_bucket, input_key = input_uri.replace("s3://", "").split("/", 1)
    output_bucket, output_key = output_uri.replace("s3://", "").split("/", 1)

    definition = {
        "jobName": event.get("jobName"),
        # assetId is threaded through so the container can preserve each input file's
        # relative path within the asset. Never derive it from S3 path segments.
        "assetId": event.get("assetId", ""),
        "databaseId": event.get("databaseId", ""),
        "stages": [{
            "type": "YOUR_STAGE",
            "inputFile": {
                "bucketName": input_bucket,
                "objectKey": input_key,
            },
            "outputFiles": {
                "bucketName": output_bucket,
                "objectDir": output_key,
            },
        }],
        "externalSfnTaskToken": event.get("externalSfnTaskToken", ""),
    }

    return {
        "jobName": event.get("jobName"),
        "definition": [json.dumps(definition)],
        "status": "STARTING",
    }
```

### Step 2: Create the CDK nested stack

Create the infrastructure under `infra/lib/nestedStacks/pipelines/yourCategory/yourPipeline/`:

```
infra/lib/nestedStacks/pipelines/
  yourCategory/
    yourPipeline/
      yourPipelineBuilder-nestedStack.ts    # Stack definition
      constructs/
        yourPipeline-construct.ts           # Infrastructure construct
      lambdaBuilder/
        yourPipelineFunctions.ts            # Lambda builder functions
```

The construct file creates:

-   AWS Batch or Amazon ECS compute resources (if using containers)
-   Lambda functions for pipeline orchestration
-   AWS Step Functions state machine
-   IAM roles and policies
-   Amazon CloudWatch log groups

### Step 3: Create the Lambda builder functions

Follow the standard Lambda builder pattern in the `lambdaBuilder/` file:

```typescript
export function buildVamsExecuteYourPipelineFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    auxiliaryBucket: s3.Bucket,
    openPipelineFunction: lambda.Function,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    kmsKey?: kms.IKey
): lambda.Function {
    const fun = new lambda.Function(scope, "vamsExecuteYourPipeline", {
        code: lambda.Code.fromAsset(
            path.join(
                __dirname,
                "../../../../../../../backendPipelines/yourCategory/yourPipeline/lambda"
            )
        ),
        handler: "vamsExecuteYourPipeline.lambda_handler",
        runtime: Config.LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        environment: {
            OPEN_PIPELINE_FUNCTION_NAME: openPipelineFunction.functionName,
        },
    });

    openPipelineFunction.grantInvoke(fun);
    return fun;
}
```

### Step 4: Add the configuration flag

Add your pipeline configuration to the `ConfigPublic` interface in `infra/config/config.ts`:

```typescript
// In the pipelines section of ConfigPublic
useYourPipeline: {
    enabled: boolean;
    autoRegisterWithVAMS: boolean;
}
```

Add backward-compatibility defaults in `getConfig()`:

```typescript
if (config.app.pipelines.useYourPipeline == undefined) {
    config.app.pipelines.useYourPipeline = {
        enabled: false,
        autoRegisterWithVAMS: true,
    };
}
```

### Step 5: Register in the pipeline builder

Add your pipeline to `infra/lib/nestedStacks/pipelines/pipelineBuilder-nestedStack.ts`:

```typescript
if (props.config.app.pipelines.useYourPipeline.enabled) {
    const yourPipelineNestedStack = new YourPipelineNestedStack(this, "YourPipelineNestedStack", {
        ...props,
        config: props.config,
        storageResources: props.storageResources,
        vpc: props.vpc,
        pipelineSubnets: pipelineNetwork.isolatedSubnets.pipeline,
        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName:
            props.importGlobalPipelineWorkflowV2FunctionName,
    });
    this.pipelineVamsLambdaFunctionNames.push(
        yourPipelineNestedStack.pipelineVamsLambdaFunctionName
    );
}
```

### Step 6: Add VPC endpoint conditions

If your pipeline uses AWS Batch, Amazon ECS, or Amazon ECR, add your pipeline's config flag to the VPC endpoint conditions in `infra/lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts`. This ensures that Batch, ECR, and ECR Docker VPC endpoints are created when your pipeline is enabled.

Pipelines that require internet access (for example, AWS Marketplace integrations) should also be added to the public/private subnet configuration condition and the ECS endpoint condition.

## Amazon S3 output path conventions

The VAMS workflow generates several Amazon S3 paths that are passed to each pipeline step. Using the correct path for each output type is critical for the workflow's process-output step to function correctly.

| Path variable                          | Bucket                    | Purpose                                                                                                                  | Versioned |
| -------------------------------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------ | --------- |
| `outputS3AssetFilesPath`               | Asset bucket              | File-level outputs: new files, file previews (`.previewFile.X`)                                                          | Yes       |
| `outputS3AssetPreviewPath`             | Asset bucket              | Asset-level preview images only (whole-asset representative image)                                                       | Yes       |
| `outputS3AssetMetadataPath`            | Asset bucket              | Metadata files produced by the pipeline                                                                                  | Yes       |
| `outputS3AssetResultsPath`             | Asset bucket (run prefix) | Structured result documents recorded on the execution; `execution.status.json` and `execution.outputs.json` are reserved | n/a       |
| `inputOutputS3AssetAuxiliaryFilesPath` | Auxiliary bucket          | Temporary working files or special non-versioned viewer data                                                             | No        |

:::note[Key distinction]
`outputS3AssetFilesPath` is for file-level outputs including `.previewFile.gif/.jpg/.png` thumbnails tied to specific files. `outputS3AssetPreviewPath` is only for asset-level preview images that represent the entire asset. Most pipelines producing file previews should write to `outputS3AssetFilesPath`.
:::

### When to use each path

-   **`outputS3AssetFilesPath`** -- Use for all standard pipeline outputs: converted files, generated thumbnails (`.previewFile.X`), and any new files that should be tracked as part of the asset.
-   **`outputS3AssetPreviewPath`** -- Use only for a single representative preview image of the entire asset. Do not use for file-level previews.
-   **`outputS3AssetMetadataPath`** -- Use for metadata JSON files (for example, `asset.metadata.json`) that the process-output step reads to update asset metadata in VAMS.
-   **`outputS3AssetResultsPath`** -- Use for structured documents that describe the run rather than the asset (a summary, a report, the reserved `execution.status.json`). Each object is recorded as one of the execution's output results (a file over about 380 KB is truncated) and nothing under it is written to the asset. See [Writing outputs](#writing-outputs).
-   **`inputOutputS3AssetAuxiliaryFilesPath`** -- Use for temporary files during processing or for special non-versioned data that the frontend reads directly (for example, Potree octree viewer files).

## Preserving relative paths in output

When a pipeline writes output files that correspond to a specific input file (for example, `.previewFile.X` thumbnails), the output must preserve the input file's relative path within the asset. The process-output step expects outputs at the same relative location as the input.

An asset file's key is the asset's root key followed by the file's relative path:
`{assetRoot}{relative_path}/{filename}`, where the relative path has zero or more subdirectories. The
root is usually `{baseAssetsPrefix}{assetId}/`. An asset created on an existing bucket folder
(`bucketExistingKey`) keeps that folder as its root, so its keys need not contain the asset ID.
An asset created from a single object key before v2.7 (a `bucketExistingKey` that named a file, which v2.7 refuses), until the upgrade step `assetLocationFileToFolder` converts it to a folder asset, holds that object at `/{file name}`, its companion folder `{key}/` and its previews; see [Files](../api/files.md#list-files).

The output paths point to the run's output folders, not to the asset. The process-output step writes
each file it finds there to the same relative path within the asset.

```
Input key:      xd130a6d6.../test/pump.e57
Output dir:     {outputS3AssetFilesPath}

Correct output: {outputS3AssetFilesPath}test/pump.e57.previewFile.gif
Wrong output:   {outputS3AssetFilesPath}pump.e57.previewFile.gif   (relative path lost)
```

The key below the output folder is the file's path in the asset without its leading `/`, every segment
kept. An asset can hold a file whose key has an empty segment right after the asset's folder: its
`relativePath` is `//x.glb`, and it is another file than `/x.glb`. To write an output at an input's path,
append the input's `relativePath` without its first `/` to the output folder. For `//x.glb` that is
`{outputS3AssetFilesPath}/x.glb`, which is written to `//x.glb`. `{outputS3AssetFilesPath}x.glb` is
written to `/x.glb`. The same rule applies to `.metadata.json` and `.attribute.json` files under
`outputS3AssetMetadataPath`: `/x.glb.metadata.json` below that folder is the metadata of `//x.glb`.

:::note[Built-in pipelines and a `//x` input]
The built-in pipelines follow this rule: for a `//x.glb` input they stage their outputs, metadata and
previews at `/x.glb` or a name derived from it below each output folder, so they are written beside
`//x.glb` (`//x.obj`, for example). A pipeline that writes its result at the input's own name, such as
the CAD STEP agent in modify mode, adds a version to `//x.glb`. The process-output step writes every
output at its staged path, so a custom pipeline that removes every leading `/` writes to `/x.glb`.
:::

### Computing the relative subdirectory

Take the subdirectory from the input file's manifest entry, not from its Amazon S3 key. The key does not
always contain the asset ID: an asset created on an existing bucket folder keeps that folder as its root,
a bucket's base prefix sits in front of the asset ID, and from the second step of a workflow on an input
can be a file an earlier step wrote, which is keyed under the run's output folder in the run bucket.

Each manifest input entry carries the file's asset-relative `relativePath` (with a leading `/`); its folder is the subdirectory.
In a `vamsExecute` Lambda it is `resolved['inputFiles'][0]['relativePath']`, which `manifestHelper.resolved_file_key(resolved)` returns normalized (`/` when the run has no input file).
A file whose key has an empty segment right after the asset's folder (`A1//x.las`) has the path `//x.las`, and its metadata record is keyed by that path, apart from the record of `/x.las`.
Pass the `relativePath` on to the container with the rest of the definition, and search the key for the asset ID
only for a launch that carries no `relativePath`:

```python
# relative_path is the input's manifest relativePath ("" when the launch named none)
# Only the first "/" is dropped: "//pump.e57" is its own file in the empty-named folder "/", not "/pump.e57".
relative = relative_path or ""
relative = (relative[1:] if relative.startswith("/") else relative).rstrip("/")
if relative:
    relative_subdir = relative.rsplit("/", 1)[0] + "/" if "/" in relative else ""
else:
    input_parts = stage_input.objectKey.split("/")
    relative_subdir = ("".join(part + "/" for part in input_parts[input_parts.index(assetId) + 1:-1])
                       if assetId and assetId in input_parts else "")  # "" at the asset root or for a key without the asset ID
# relative_subdir is "" or ends in "/" ("scans/a/", "/" for "//pump.e57", "a//" for "/a//pump.e57");
# append it and the file name to the output folder as they are: f"{output_dir}{relative_subdir}{name}"
```

To read another file of the same asset, join its asset-relative path to the entry's `assetRootS3Key` in
the bucket `assetRootBucket`, never in the entry's `bucket`: an input an earlier step rewrote is read
from the run bucket while its asset root stays in the asset bucket. `assetRootS3Key` is the asset's
location as its keys start, with no leading `/`. For a folder asset it ends in `/`, and the path joins
without its first `/` (`scans/` and `/sub/b.glb` name `scans/sub/b.glb`). For a single-file asset it is
the object's own key, and the asset's other files are in its companion folder (`scans/model.glb` and
`/extras/a.txt` name `scans/model.glb/extras/a.txt`).

## Threading assetId through the pipeline

The task body does not carry `assetId`. Resolve it from the manifest in the `vamsExecute` Lambda, then
thread it through every stage of the chain. Never attempt to derive the asset ID from Amazon S3 path
segments.

```mermaid
flowchart LR
    A[Manifest<br/>inputManifestS3Location] --> B[vamsExecute Lambda<br/>resolves assetId]
    B --> C[constructPipeline Lambda<br/>includes assetId in definition]
    C --> D[Container<br/>reads assetId from definition]
```

```python
# In vamsExecute Lambda: resolve assetId from the manifest
resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)
message_payload = {
    "assetId": resolved["assetId"],
    # ... other fields
}

# In constructPipeline Lambda: include in definition
definition = {
    "assetId": event.get("assetId", ""),
    # ... stages
}

# In container: read from pipeline definition
asset_id = pipeline_definition.get("assetId")
```

The helper takes the identity from the manifest's first input file, and for a pipeline whose
`inputFileArity` is `none` it falls back to the manifest's `outputTarget` block — so the same call
covers a run that selects no input file.

## The pipeline input contract

Every pipeline -- regardless of execution type -- receives the **same input body**. Only the envelope
differs: an AWS Lambda `Payload`, an Amazon SQS `MessageBody`, an Amazon EventBridge event `Detail`, or
AWS Deadline Cloud job parameters.

The body is deliberately small. It carries the workflow-execution identity, the run's I/O bucket, the
executing-user context, and the **S3 locations of two files**. Everything about the pipeline's inputs
and outputs -- the resolved input files, output and auxiliary locations, asset identity, and
orchestration configuration -- is read from the manifest, not from the body. That keeps the body
input-file-agnostic and multi-file ready.

### Body fields

| Field                                  | Always present | Purpose                                                                    |
| -------------------------------------- | -------------- | -------------------------------------------------------------------------- |
| `workflowDatabaseId`                   | Yes            | Database owning the workflow                                               |
| `workflowId`                           | Yes            | Workflow being executed                                                    |
| `workflowExecutionId`                  | Yes            | This execution's identifier                                                |
| `workflowExecutionS3InputOutputBucket` | Yes            | Bucket holding the run's input manifest, configuration, and output staging |
| `executingUserName`                    | Yes            | User who started the execution                                             |
| `executingRequestContext`              | Yes            | Same value as `executingUserName` (kept for compatibility)                 |
| `inputManifestS3Location`              | Yes            | **The manifest** -- the pipeline's real input contract (see below)         |
| `inputConfigurationS3Location`         | Yes            | The rendered per-pipeline configuration (the resolved template body)       |
| `TaskToken`                            | Callback only  | Present only when the pipeline sets `waitForCallback` to `"Enabled"`       |

:::warning[Input and output paths are not in the body]
The body carries no `inputS3AssetFilePath` and no output paths. Read them from the manifest instead --
a pipeline that indexes the body for those keys fails on its first invocation.
:::

### Reading the manifest

Fetch the object at `inputManifestS3Location` and resolve it with the shared helper each pipeline
vendors as `manifestHelper.py`. The helper returns a flat dictionary of resolved values, so pipeline
code does not parse the envelope itself:

```python
import manifestHelper

data = json.loads(event["body"]) if isinstance(event.get("body"), str) else event["body"]
resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)

resolved["inputFiles"]                              # every resolved input file
resolved["inputS3AssetFilePath"]                    # first input file, as s3://bucket/key
resolved["assetId"], resolved["databaseId"]         # asset identity
resolved["outputS3AssetFilesPath"]                  # file-level outputs
resolved["outputS3AssetPreviewPath"]                # asset-level previews
resolved["outputS3AssetMetadataPath"]               # metadata outputs
resolved["outputS3AssetResultsPath"]                # structured result documents (see Writing outputs)
resolved["inputOutputS3AssetAuxiliaryFilesPath"]    # temporary working files
resolved["inputVersionId"]                          # S3 version of the first input file ("" for none)
```

Seven behaviors are worth knowing:

-   **Read the input at its recorded version.** Each manifest input file carries the S3 `versionId` the
    run reads it at: the version selected at launch, or the one current when the run started.
    `inputVersionId` is the first file's, and `manifestHelper.input_version_id(entry)` returns any
    entry's; both are `""` when there is no version to send (a folder selection or an unversioned
    bucket). An object written while the bucket's versioning was off has the version id `"null"`, which
    Amazon S3 accepts on a read like any other. Pass a non-empty value as `VersionId` on every
    read of the input file. A read without it returns whatever is current when your compute starts,
    which is a different file whenever a newer version was uploaded in between. Your role needs
    `s3:GetObjectVersion` on the asset bucket for such a read.

-   **`assetId` and `databaseId` come from the manifest's first input file.** For a pipeline with
    `inputFileArity: "none"` there are no input files, so they fall back to the execution's output
    target (`outputAssetId` / `outputDatabaseId`).
-   **Metadata arrives as a grouped envelope** at `inputMetadataS3Location`. Use the helper's
    accessors -- `asset_metadata_for`, `file_metadata_for`, `file_attributes_for`, and
    `database_metadata_for` -- to resolve records for a specific `(databaseId, assetId, fileKey)`
    rather than indexing the envelope directly.
-   **Each `inputFiles` entry is self-locating.** It carries the file's asset-relative `relativePath`;
    its S3 location by bucket name (`bucket`, `key`, and `versionId` -- empty on an unversioned
    bucket); its asset identity (`databaseId`, `assetId`, and the asset's root folder,
    `assetRootS3Key` in the bucket `assetRootBucket`, with no leading `/`); its auxiliary-bucket
    preview prefix (`auxPreviewPrefix`); `bucketId`, the asset bucket's registration id; and the
    bucket's placement -- `bucketRegion`, the Region the bucket is in (`""` for the deployment
    Region), and `bucketAccountId`, its owning account when that is not the deployment account
    (`""` otherwise). A folder input (a `key` ending in `/`, or the whole asset) whose asset holds the
    location of another asset inside it also carries `excludeLocations`, those stored locations, in every step's manifest: their
    keys are the other assets' files, so a pipeline that lists the folder leaves out every key one of
    them holds (a folder location holds every key under it; a single-file location, which an asset
    created on a file before v2.7 keeps until the upgrade converts it, its own key, the keys under `{key}/` and its previews). Read S3 with `bucket`, through a client for `bucketRegion`
    (`manifestHelper.s3_client_for_region`); the resolved inputs expose the first file's Region as
    `inputBucketRegion` and the output bucket's as `outputBucketRegion`. From the second step of a
    workflow on, an input that an earlier step rewrote is read from the run's output bucket, so its
    `bucket` is that bucket while `assetRootBucket` stays the asset's; join the asset root with
    `assetRootBucket`, never with `bucket`. `bucketId` is for a consumer
    downstream of the pipeline that must resolve the registered bucket row itself -- the vector
    indexer does, from the embedding event a pipeline publishes -- and is `""` only on an entry no
    asset row produced.
-   **`assetNestedLocations` lists the assets stored inside each input asset.** VAMS writes it into
    every step's manifest when the step starts: one record per input asset root in which other assets are
    stored, `{"bucket", "assetRootS3Key", "locations"}`, matching an entry's `assetRootBucket` and
    `assetRootS3Key`. A root with no record has none. `locations` is `null` when VAMS cannot list them
    (the asset location index is not ready or cannot be read, or the manifest would list more than 2,000,
    in which case the root that passes the bound and every later root are `null`).
    The field is optional and most pipelines ignore it. A pipeline that reads a file of the run's asset
    named by a run setting, rather than by an input, uses it to accept only the asset's own files: it
    refuses a key one of the locations holds, and refuses every such file when the field, the root's
    record or its `locations` cannot be read. The NVIDIA Cosmos control paths work this way. Read it
    from the manifest only, never from the run's settings.
-   **`inputAssets` names each input asset and whether VAMS would hand out its content.** VAMS writes
    it into every step's manifest when the step starts: one record per distinct input asset,
    `{"databaseId", "assetId", "assetName", "isDistributable", "quarantineBlocked"}`.
    `quarantineBlocked` is `true` when `app.compliance.quarantineBlocksDownload` is on and the asset is
    quarantined without a granted exception, and always `false` while the block is off. A value VAMS
    could not read is `null`, and an asset that is no longer in VAMS has no record. A pipeline that
    sends an asset's files out of VAMS refuses the run unless `isDistributable` is `true` and
    `quarantineBlocked` is `false`, and refuses it when the field or the asset's record is missing. Take
    the asset's name and state from here rather than from VAMS tables: a pipeline reads no VAMS table.
-   **`customTemplateOverrideUsed` says whether the step's configuration is the pipeline's saved
    template.** VAMS writes it into every step's manifest when the step starts: `true` when the run
    supplied a custom template override for the step, and `false` otherwise (the configuration is the
    chosen saved template with its tags filled in, or the step has none). The field is optional and most pipelines ignore
    it. A pipeline that takes a setting only from its saved template, as the NVIDIA Isaac Lab custom
    environment package settings are, refuses the setting when the field is `true` or missing. Read it
    from the manifest only, never from the run's settings.

### The metadata envelope

Asset, file, and database metadata travel in one envelope. Asset metadata and per-file metadata and
attributes are grouped under `assets`; database metadata belongs to no asset and sits in its own
top-level `databases` list:

```json
{
    "schemaVersion": 2,
    "assets": [
        {
            "databaseId": "engineering",
            "assetId": "building-01",
            "assetData": { "assetName": "Building 01", "description": "", "tags": [] },
            "files": [
                { "fileKey": "/", "metadata": { "site": "north" } },
                {
                    "fileKey": "/models/building.fbx",
                    "metadata": { "revision": "C" },
                    "attributes": { "units": "meters" }
                }
            ]
        }
    ],
    "databases": [{ "databaseId": "engineering", "metadata": { "program": "apollo" } }]
}
```

Read the envelope through the accessors rather than by indexing it:

-   The `fileKey` `/` record holds the **asset-level** metadata; a named key such as
    `/models/building.fbx` holds that file's metadata and attributes. `attributes` is present only
    where a file carries them.
-   `databases` carries **one entry per database** the run captured metadata from — a run whose input
    files span several databases carries several entries. The key is present only when the run
    captured database metadata at all, so treat its absence as "no database metadata" rather than
    expecting an empty list. `database_metadata_for(body, databaseId)` returns that database's
    metadata, or an empty object when the envelope holds no entry for it.
-   Database metadata is input only. A pipeline writes metadata back to assets and files; there is no
    database metadata output.

#### Opt-in sections: per-file records for whole-asset runs, and the metadata schema

Two `metadataInputs` keys add content the envelope does not otherwise carry. Both default to
`false`; a step receives a section only when the workflow and that step's own pipeline (or chosen
template's `overrides`) both turn it on, and with both keys off the envelope is exactly the shape
shown above.

A chosen template's `overrides.metadataInputs` replaces the pipeline's whole map, and a key the
template's map leaves out reads at its default, not at the pipeline's value. A template whose map
does not name `assetFileMetadata` and `metadataSchema` therefore turns both off for a step that uses
it. A workflow response's `aggregateWorkflowPipelineMetadataInputs` is computed from the pipelines' own
maps without template overrides (`includesTemplateOverrides: false`), so it does not show a section a
template turns on or off.

-   **`assetFileMetadata`** — for a whole-asset (`/`) or folder (`/folder/`) selection, the asset
    group's `files` also lists one record for each current file under the selection, marked
    `"expanded": true`, with the file's `metadata` and/or `attributes` as `fileMetadata` and
    `fileAttributes` allow. The group gains a `fileExpansion` block that says whether the list is
    complete:

    ```json
    "fileExpansion": {
        "selections": ["/"],
        "expandedFileCount": 500,
        "omittedFileCount": 1240,
        "omittedFileCountExact": true
    }
    ```

    Archived files, folder markers, generated preview files (`*.previewFile.*`), and files the workflow's `inputFileFilters.exclude` names are not listed (the list is matched against the path inside the asset, in any letter case; a workflow with an exclude list gets fewer records than it did before the list was honored).
    At most 500 files are expanded per selection, the first ones in key order, and the selected and
    expanded file records of one execution together stay within its 1,000-file input limit. A cut is
    also returned to the caller as an execute warning. `file_metadata_for` and `file_attributes_for`
    read an expanded record like any other file record.

-   **`metadataSchema`** — a top-level `metadataSchemas` list carries, per involved database, the
    aggregated schema fields that apply there (the database's own schemas and the `GLOBAL` ones) and
    the database's `restrictMetadataOutsideSchemas` flag:

    ```json
    "metadataSchemas": [
        {
            "databaseId": "engineering",
            "restrictMetadataOutsideSchemas": true,
            "assetMetadata": [
                {
                    "metadataFieldKeyName": "category",
                    "metadataFieldValueType": "inline_controlled_list",
                    "required": true,
                    "controlledListKeys": ["part", "scene"],
                    "defaultMetadataFieldValue": "part",
                    "metadataSchemaMultiFieldConflict": false
                }
            ],
            "fileMetadata": [
                {
                    "metadataFieldKeyName": "material",
                    "metadataFieldValueType": "string",
                    "required": false,
                    "controlledListKeys": [],
                    "defaultMetadataFieldValue": null,
                    "metadataSchemaMultiFieldConflict": false,
                    "fileKeyTypeRestriction": [".glb", ".usd"]
                },
                {
                    "metadataFieldKeyName": "weight",
                    "metadataFieldValueType": "number",
                    "required": false,
                    "controlledListKeys": [],
                    "defaultMetadataFieldValue": null,
                    "metadataSchemaMultiFieldConflict": false,
                    "fileKeyTypeRestriction": []
                },
                {
                    "metadataFieldKeyName": "weight",
                    "metadataFieldValueType": "string",
                    "required": false,
                    "controlledListKeys": [],
                    "defaultMetadataFieldValue": null,
                    "metadataSchemaMultiFieldConflict": true,
                    "fileKeyTypeRestriction": [".obj"]
                }
            ],
            "fileAttributes": []
        }
    ]
    ```

    A file field is listed once per file-extension reach, because VAMS validates a file only against
    the schemas whose file type restriction admits it: an entry with an empty
    `fileKeyTypeRestriction` covers every file that no other entry of the same field lists, and an
    entry listing extensions covers files with those extensions. To find a field's definition for a
    file, take the entry of that field whose `fileKeyTypeRestriction` lists the file's extension, or
    else the entry with an empty list; if neither exists, the field does not apply to that file. A
    file with no extension, such as `README` or `rev.2/LICENSE`, takes the entry with an empty list,
    or none, because VAMS validates it only against schemas with no file type restriction (see
    [File type restriction matching](../user-guide/metadata-management.md#file-type-restriction-matching)).
    In the example, `weight` is a number for a `.glb` file and a conflicting field for an `.obj` file.
    With `restrictMetadataOutsideSchemas` on, VAMS limits a file's metadata, or its attributes, to the
    fields this rule gives that file, and only when it gives at least one; a file that no field reaches
    accepts any key. A field that two schemas reaching the same files define differently is reported for those
    files with `metadataSchemaMultiFieldConflict: true` and the type VAMS falls back to (`string`,
    optional).
    The list carries at most 20 databases. A database whose schema the user running the workflow may
    not read is left out, and the launch carries a warning, so treat a missing entry as "no schema
    available" rather than "no schema defined".

The entities a run captures follow from its own selection: every input file's asset, every asset the
execution named purely as a metadata source, and every distinct database of those assets. A run with
no input files captures the single database the execution named. Naming metadata sources is optional
at every arity and nothing enforces it, so a pipeline that requires particular metadata to run checks
for it itself and fails its own step when it is absent.

Metadata is bounded per entity, so a pipeline should not assume it received every key a large entity
holds. Each database, each asset, each file's metadata, and each file's attributes carries at most
1,000 entries and 300 KB, each measured on its own — a run over three databases, five assets, and ten
files therefore carries up to 1,000 entries for each of the three databases, each of the five assets,
and each of the ten files. Entries are retained in key order, so a bounded entity yields the same
subset on every run, and the execution that captured it returns a warning naming the bounded entity.

### Writing outputs

Write to the resolved output locations, preserving each input file's relative path within the asset.
The workflow's process-output step then moves the results onto the asset. Metadata write-back has its
own file convention:

| Output          | Location                    | Naming                                                                            |
| --------------- | --------------------------- | --------------------------------------------------------------------------------- |
| Files           | `outputS3AssetFilesPath`    | Preserve the input's relative path                                                |
| File previews   | `outputS3AssetFilesPath`    | `{inputFile}.previewFile.{ext}` (png, jpg, jpeg, gif, svg, webp, bmp)             |
| Asset preview   | `outputS3AssetPreviewPath`  | Any allowed image name                                                            |
| File metadata   | `outputS3AssetMetadataPath` | `{targetFilePath}.metadata.json`                                                  |
| File attributes | `outputS3AssetMetadataPath` | `{targetFilePath}.attribute.json`                                                 |
| Asset metadata  | `outputS3AssetMetadataPath` | `asset.metadata.json` (reserved basename)                                         |
| Results         | `outputS3AssetResultsPath`  | Any name except the reserved `execution.status.json` and `execution.outputs.json` |

A pipeline that backs a compliance rule reports its measurements in one results file,
`compliance-output.json`; see
[Building a pipeline for compliance checks](../user-guide/compliance.md#building-a-pipeline-for-compliance-checks).

Metadata and attribute files share one body:
`{"metadata": [{"metadataKey": "...", "metadataValue": "..."}], "updateType": "update"}`, adding
`"type": "metadata"` or `"type": "attribute"`. The file-name suffix decides where the values land and
`type` is corrected to match it, so the file name is authoritative. `updateType` is `update` (upsert)
or `replace_all`. Only keys ending in `.metadata.json` or `.attribute.json` are consumed -- a
differently-named file is ignored silently, which looks like a pipeline that simply produced no
metadata. `asset.metadata.json` is reserved for asset-level values: any other `*.metadata.json` is
read as file-level, with its target path taken from the file name.

:::note[Write-back and schema restrictions]
A database's `restrictMetadataOutsideSchemas` setting applies to user and API metadata writes, not to
pipeline write-back. A pipeline can write keys that no metadata schema declares. Once stored, those
keys pass the restriction on later user and API edits of the same record, including value changes, so
a pipeline that adds fields does not block later edits. A user or API write still cannot add a new key
the schema does not declare.

Write-back is not checked against schema value types or controlled lists either. A stored value the
schema would refuse does not block later user edits of other fields, but a user who changes that value
must give one the schema accepts.

Write-back is also exempt from the limit of 500 metadata records per entity, so a pipeline can store
more than 500 records on an asset or file. While a record holds more than 500, user and API creates and
`update` requests on it are refused, even ones that change only existing keys. Keep the number of keys
a pipeline writes within the limit, or have users trim the record with a `replace_all` of 500 items or
fewer or with deletes.
:::

:::tip[A pipeline can annotate a file it produces in the same run]
Files written to `outputS3AssetFilesPath` are ingested onto the asset **before** the metadata path is
read, so metadata naming a newly produced file is applied to a file that already exists. Write both in
one execution; no second pass is required.

Name the metadata file after the relative path the pipeline wrote under `outputS3AssetFilesPath` --
not the absolute Amazon S3 key, and without the workflow's output base-execution path extension: the
process-output step applies that extension itself when it derives the target, so the derived target is
the file's final **asset-relative** path. The asset-level `asset.metadata.json` is unaffected by the
extension. Metadata naming a file whose ingestion failed is rejected and the execution is recorded as
failed, so metadata values never accumulate against files that did not land.
:::

:::note[Reporting a failure after the outputs are written]
A pipeline that has already written its outputs and then meets a failure it wants recorded -- a denied
model call after the attribute file landed, for example -- writes `execution.status.json` directly under
`outputS3AssetResultsPath` with the body `{"status": "FAILED", "error": "<code>", "cause": "<text>"}`
(`error` up to 256 characters, `cause` up to 1,024) and returns normally: no raise, and on a task-token
pipeline still `SendTaskSuccess`. The process-output step ingests every output as usual, then reads the
status object and records the execution `FAILED` with `executionError` set to `<error>: <cause>`.
`"status": "SUCCEEDED"`, or no object, leaves the outcome to the write-back result. The object is also
recorded as an ordinary results row, so the report is readable from the execution record.

A status object the step cannot use records the execution `FAILED` with a message saying the status file
could not be read: an empty or malformed file, one that is not UTF-8 text, one over about 380 KB (it is
not read), or valid JSON that is not an object whose `status` is exactly `SUCCEEDED` or `FAILED`. A
crash that raises keeps the existing contract -- the task fails and staged outputs are not ingested -- so
use the status object for failures the pipeline chooses to record.
:::

### Writing into an asset directly

Most pipelines write outputs to the paths the manifest names and let the workflow ingest them. A pipeline that writes an object into an asset's location itself must stamp it so VAMS can tell which workflow wrote it. Put these six S3 user metadata keys on every object, using the asset's `databaseId` and `assetId` exactly as VAMS stores them, and write with `ACL: bucket-owner-full-control`:

| Key                              | Value                                       |
| -------------------------------- | ------------------------------------------- |
| `databaseid`                     | The asset's database id                     |
| `assetid`                        | The asset id                                |
| `vams-changesource`              | `workflowExecution`                         |
| `vams-changeuserid`              | The user the run acts for, or `SYSTEM_USER` |
| `vams-changeworkflowid`          | The workflow id                             |
| `vams-changeworkflowexecutionid` | The workflow execution id                   |

VAMS never rewrites a directly written object. Its bucket sync records the new version in the file's history under the workflow and execution the stamp names; an object without the stamp is recorded as a `direct` change. List each write in `execution.outputs.json` directly under `outputS3AssetResultsPath` so the execution's output files name it:

```json
{
    "schemaVersion": 1,
    "directWrites": [
        {
            "relativeFileKey": "/.vams-catalog/schema.json",
            "versionId": "<S3 VersionId>",
            "bytes": 120
        }
    ],
    "directWritesOmitted": 0
}
```

Each entry appears on the execution as an output file of type `directWrite` (or `directWriteCopy` when `unchangedCopy` is `true`), after the staged files. An entry whose path is not a file of the output asset is not recorded, and the execution's result log counts it. A file over 8 MiB, or one that is not valid, fails the execution. A workflow's file-upload trigger never fires on an object that workflow wrote itself, and fires on another workflow's output only when trigger chaining is allowed. S3 user metadata takes ASCII characters only, so an asset id with other characters cannot be stamped this way.

### Publishing embeddings for vector search

A pipeline can contribute embeddings to [natural-language search](../concepts/vector-search.md) without touching the vector table: the SYSTEM GenAI metadata pipeline does it, and any pipeline whose role holds `events:PutEvents` on the VAMS orchestration bus can do the same. Write the embedding document to the auxiliary bucket under the execution's temporary prefix, then publish one event per file version:

| Field        | Value                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Source`     | The manifest's `systemConfig.orchestrationEventPrefix`                                                                                                                                                                                                                                                                                                                                                                 |
| `DetailType` | `vector.embedding.ready`                                                                                                                                                                                                                                                                                                                                                                                               |
| `Detail`     | `schemaVersion: 1`, `databaseId`, `assetId`, `filePath`, `versionId`, `contentEtag`, `bucketId`, `fileClass`, `fileExt`, `fileSize`, `contentType`, `embeddingModelId`, `embeddingDimensions`, `analysisModelId`, `sourceModalities`, `pipelineExecutionId`, `workflowExecutionId`, `generatedAt`, `documentS3Location`, `segmentKey`, `segmentKind`, `segmentLabel`, `segmentStartMs`, `segmentEndMs`, `segmentCount` |

The document at `documentS3Location` carries the same fields plus `embedding` (the vector) and `sourceText`. The vector indexer reads it, writes the item, marks the file's other versions as not latest, and deletes the document; it drops a document whose `embeddingModelId` or `embeddingDimensions` differ from the deployed index, so read both from the deployment's `app.vectorSearch` configuration. Never publish the vector inside the event itself. `sourceText` is stored on the vector item exactly as published, so treat it as content at rest: the SYSTEM GenAI metadata pipeline screens the text it embeds through its Amazon Bedrock guardrail's `ApplyGuardrail` operation first and publishes the masked output (see [Amazon Bedrock guardrail](system-genai-metadata.md#amazon-bedrock-guardrail)); a custom producer that embeds file text should do the same rather than publish the raw excerpt.

A pipeline may publish **several vectors for one file version** — a time window of a video, a chunk of a document — by giving each document and event a distinct `segmentKey` (at most 32 bytes; a fixed-width key that sorts in content order, such as `t` plus a 10-digit start millisecond or `c` plus a 6-digit 1-based ordinal), a `segmentKind` of `videoTime` or `textChunk`, a human-readable `segmentLabel`, `segmentStartMs` and `segmentEndMs` for `videoTime` (null otherwise), and the run's total in `segmentCount`. Publish the whole-file vector with `segmentKey` empty, `segmentKind` `none`, and the same `pipelineExecutionId` as its segments: when the indexer writes a whole-file document it deletes the same version's segment vectors that carry a **different** `pipelineExecutionId`, so an earlier run's windows or chunks do not outlive the run that replaced them. A `Detail` without the six fields is indexed as a whole-file vector (`segmentKey` empty, `segmentKind` `none`, `segmentCount` 0); a key over 32 bytes or an unknown kind is logged and dropped. Search collapses a file's vectors to one hit — see [Vector search](../concepts/vector-search.md) — and the SYSTEM GenAI metadata pipeline's [video windows](system-genai-metadata.md#video-windows) and [content chunks](system-genai-metadata.md#content-chunks) are the worked example.

## Callbacks

When `waitForCallback` is `"Enabled"`, the body includes `TaskToken` and the workflow waits. The
pipeline must report completion, or the execution waits until its task timeout:

```python
import boto3, json

sfn_client = boto3.client("stepfunctions")

# On success
sfn_client.send_task_success(taskToken=task_token, output=json.dumps({"status": "SUCCEEDED"}))

# On failure -- always send this, or the workflow hangs to its timeout instead of failing fast
sfn_client.send_task_failure(
    taskToken=task_token, error="ProcessingError", cause="Description of what went wrong"
)
```

The pipeline's execution role needs both `states:SendTaskSuccess` and `states:SendTaskFailure`.
Granting only success is a common omission: the pipeline then cannot report failure, so a failed run
waits for the full task timeout instead of failing immediately.

Synchronous AWS Lambda pipelines (`waitForCallback` disabled) return normally and receive no
`TaskToken`. Amazon SQS, Amazon EventBridge, and AWS Deadline Cloud pipelines are asynchronous;
Deadline Cloud always uses the callback.

### Every failure route reports the token

The routes that most often go unreported are the ones that fail **before** the processing container or job
starts — a manifest that resolves to the wrong input-file count, an unreadable input configuration, a
malformed request body. On those paths nothing downstream exists to report the outcome, so the entry-point
Lambda is the only place that can.

Cover every path that ends the invocation without success:

-   each `except` block, including a broad catch-all;
-   every early `return` that emits a `4xx` **after** the token has been parsed from the body;
-   the result of any nested `RequestResponse` invoke, checked for `FunctionError` as well as
    `StatusCode` -- a nested function that raised reports 200 with `FunctionError` set, and reading only
    the status turns that failure into an unreported success.

An early return that fires before the body is parsed carries no token and needs no callback.

A nested function's own callback attempt should propagate rather than swallow its error. When a nested
Lambda's `SendTaskFailure` fails -- a transient error, a stale token, a missing grant on that one role --
letting the error escape sets `FunctionError` on the invoke, so the caller sees the failure and reports the
token under its own role. Catching it there returns a payload-level `4xx` under a clean invoke, which the
caller does not inspect, and the task hangs for its full timeout. A duplicate `SendTaskFailure` against a
token that was already failed raises `TaskDoesNotExist`, which the caller's own callback helper logs.

:::warning[Verify the grant on the entry-point function, not the pipeline]
A pipeline's AWS CDK builder file usually grants `states:SendTaskSuccess` and `states:SendTaskFailure` to
its own callback-sending functions, so searching the file finds the actions even when the entry-point
function lacks them. Scope the check to the function that receives the token:

```bash
awk '/export function build.*VamsExecute/,/^}/' <builder>.ts | grep -c SendTaskFailure
```

Without the grant, `send_task_failure` raises `AccessDeniedException`, the handler logs it, and the
workflow task waits for its full timeout — the same behavior as omitting the call, distinguishable only by
a log line.
:::

Three details make the callback reliable:

-   **Report before propagating.** Send the callback, then re-raise or return the error, so the original
    cause still reaches Amazon CloudWatch Logs.
-   **Make the call conditional on a token.** A direct invocation carries no `TaskToken`; the callback
    helper returns without calling AWS Step Functions rather than failing on the missing value.
-   **Keep `error` within 256 characters and put the readable sentence in `cause`.** `error` is a short
    code — the AWS Step Functions API caps it at 256 characters — and the execution record renders
    `executionError` as `<error>: <cause>`, so a `cause` must not start with the code. The API accepts a
    `cause` of up to 32,768 characters and the execution record keeps the first 16 KiB; make its first line
    one operator-readable sentence and put the full detail in the log entry.

## Registering sub-processes and logs

VAMS can only stop, and only read logs from, the resources a pipeline tells it about. A pipeline that
starts its own nested state machine, submits its own compute job, or writes to its own log group should
report each one — otherwise aborting the VAMS execution leaves that work running, and its logs are
unreachable from the execution view.

Report a resource by publishing a registration event to the orchestration bus. The bus name is injected
into the pipeline's Lambda environment by the CDK, and the event source prefix arrives on the payload:

```python
events_client.put_events(Entries=[{
    "EventBusName": ORCHESTRATION_BUS_NAME,
    "Source": orchestration_event_prefix,
    "DetailType": "pipeline.execution.register",
    "Detail": json.dumps({
        "pipelineExecutionId": pipeline_execution_id,
        "subExecution": {"resourceType": "stepFunctionsExecution",
                         "stateMachineArn": state_machine_arn,
                         "executionArn": sub_execution_arn,
                         "label": "Thumbnail processing"},
        "logs": [
            {"logGroupArn": log_group_arn, "logGroupName": log_group_name,
             "sourceType": "stateMachine", "label": "Thumbnail state machine"},
            {"logGroupArn": batch_log_group_arn, "logGroupName": batch_log_group_name,
             "logStreamPrefix": f"{job_definition_name}/default/",
             "stageName": "ThumbnailBatchJob", "sourceType": "batch",
             "label": "ThumbnailBatchJob container"},
        ],
    }),
}])
```

Registration is **best-effort by design**: wrap it so a registration failure is logged and ignored rather
than failing a pipeline whose real work already started. Re-reporting the same location is safe — a log
entry is identified by its group and stream (or prefix), so an at-least-once event delivery does not
duplicate it, and a redelivery that adds a `stageName`, `label`, or `sourceType` the stored entry lacks
fills them in. At most 50 log entries and 50 sub-processes are kept per pipeline execution.

The `Source` must end in `.pipeline.<pipelineExecutionId>` for the pipeline execution the detail names —
the prefix on the payload already has that form — and an event whose source names another pipeline
execution is ignored. Each `logs[]` entry takes a location (`logGroupArn` or `logGroupName`, and optionally
`logStreamName` or `logStreamPrefix`) plus three optional descriptors: `stageName`, the state of your nested
state machine the log belongs to (1–80 printable characters, matching the ASL state name exactly); `label`,
a display name (1–128 characters); and `sourceType`, one of `stateMachine`, `lambda`, `batch`, `ecs`,
`container`, `custom` (anything else is stored as `custom`). `subExecution` takes the same `stageName` and
`label`. The descriptors are what let the execution view label each log source and tie it to a stage; an
entry without them is still read, with the log group's name as its label. For an AWS Batch job, register
the group the job definition writes to with `logStreamPrefix` set to `<jobDefinitionName>/default/`, the
prefix of the streams AWS Batch creates (`<jobDefinitionName>/default/<ecs-task-id>`). Which group that is
depends on the job definition's log configuration: a Fargate job definition that routes its output through
the `awslogs` driver writes to the group it names — for the built-in Fargate pipelines, a VAMS-owned,
KMS-encrypted `/aws/vendedlogs/Pipelines/<Name><hash>` group — while a job definition with no log
configuration, such as the built-in GPU pipelines, writes to AWS Batch's default `/aws/batch/job`.
Registering a group the container does not write to is not caught at deploy time; the execution view
resolves a stream in a group that holds nothing. A prefix registered on the pipeline execution is what
allows VAMS to read the container stream, which does not print the execution id, without the
execution-scope filter.

For a pipeline deployed by the VAMS CDK, the builder of the lambda that publishes the event — the
`openPipeline`-equivalent, not the `vamsExecute` entry point — supplies these values. It sets
`ORCHESTRATION_BUS_NAME` from `storageResources.eventBridge.orchestrationBus.eventBusName`, grants the
function `events:PutEvents` with `orchestrationBus.grantPutEventsTo(fn)`, and passes the name and ARN of
the Amazon CloudWatch Logs group the construct created for the nested state machine. For an AWS Batch
pipeline it spreads one of the two helpers in `infra/lib/helper/batchJobLogGroup.ts`, each of which sets
`BATCH_JOB_LOG_GROUP_NAME` and `BATCH_JOB_LOG_GROUP_ARN` in the form the `CLOUDWATCH_LOG_GROUP_ARN`
validator accepts: a Fargate pipeline spreads `vendedBatchJobLogGroupEnvironment(containerLogGroup)` with
the VAMS-owned `/aws/vendedlogs/Pipelines/<Name><hash>` group it passed to `BatchFargatePipelineConstruct`
as `logGroup` (the Potree viewer, whose two job definitions write to two groups, sets `PDAL_` /
`POTREE_JOB_LOG_GROUP_NAME` / `_ARN` per job instead), while a GPU pipeline whose job definition sets no
log configuration spreads `batchJobLogGroupEnvironment()`, which names AWS Batch's default `/aws/batch/job`.
The builder also sets `BATCH_JOB_DEFINITION_NAME` to the job definition's
**name**: a Fargate `EcsJobDefinition`'s `.jobDefinitionName`, the `jobDefinitionName` prop of a named
`CfnJobDefinition`, or `jobDefinitionNameFromRef(jobDefinition.ref)` for an unnamed one. The Ref is an ARN
with a revision, and a `:` in the prefix fails the `LOG_STREAM_NAME` validator, which leaves the container
source permanently unscoped.

```typescript
import { vendedBatchJobLogGroupEnvironment } from "../../../../../helper/batchJobLogGroup";

const fun = new lambda.Function(scope, "openPipeline", {
    // code, handler, runtime, layers, timeout, memorySize, vpc as in the other builders
    environment: {
        STATE_MACHINE_ARN: pipelineStateMachine.stateMachineArn,
        ORCHESTRATION_BUS_NAME: orchestrationBus.eventBusName,
        STATE_MACHINE_LOG_GROUP_NAME: stateMachineLogGroup.logGroupName,
        STATE_MACHINE_LOG_GROUP_ARN: stateMachineLogGroup.logGroupArn,
        // Fargate: the group the job definition writes to; a GPU pipeline with no log
        // configuration spreads ...batchJobLogGroupEnvironment() instead.
        ...vendedBatchJobLogGroupEnvironment(containerLogGroup),
        BATCH_JOB_DEFINITION_NAME: batchPipeline.batchJobDefinition.jobDefinitionName,
    },
});

pipelineStateMachine.grantStartExecution(fun);
orchestrationBus.grantPutEventsTo(fun);
```

`stageName` is the state's name in the nested state machine's definition; with the CDK that is the construct
id of the task, since no construct sets `stateName`. A pipeline deployed outside the VAMS CDK sets the same
environment values itself and needs `events:PutEvents` on the orchestration bus.

| Register                                  | So that                                                                                                                                                                             |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A nested Step Functions execution         | Aborting the VAMS execution stops it, its state history appears in the execution's logs, and the execution view reports each of its stages with a status derived from that history. |
| A log group the pipeline writes to        | It is listed as a log source of the step, labelled and tied to its stage, and its events appear under the step's logs without an operator needing to know where the pipeline logs.  |
| A compute job the pipeline submits itself | Aborting terminates the job rather than leaving it running and billing, and its status and container log stream are resolved from the job itself.                                   |

Pipelines and their state machines built for VAMS should carry the tag `vams:stackname`, with the deployment's core stack name as the value. The state machines VAMS deploys with CDK carry it. The workflow state machines the workflow service creates at run time do not carry it today. A pipeline you deploy yourself, such as an external bridge stack, should add the tag. The abort and stop permissions of the API are account-wide today. A future version may restrict them to tagged state machines, and would first tag the run-time state machines when they are created.

`resourceType` is what keeps this open-ended: the registration path validates and stores whichever locator
keys are reported (`executionArn`, `jobId`, `jobArn`, `taskArn`, `clusterArn`, `farmId`, `queueId`,
`trainingJobArn`, `pipelineExecutionArn`, or a generic `arn`). A type VAMS cannot stop is still recorded with
its `label` and `stageName`, the execution view shows it with `abortable: false`, and an abort lists it under
`notAbortable` instead of silently forgetting it.

### What registration enables

A registration is a durable record on the pipeline-execution row, and three separate capabilities read it.
Registering once is what turns each of them on:

| Capability             | Reads                                                                                                        | Behavior without registration                                                                                                              |
| ---------------------- | ------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------ |
| **Abort**              | `registeredSubExecutions`                                                                                    | Aborting the VAMS execution stops the workflow but leaves the pipeline's own work running — and billing.                                   |
| **Logs**               | `registeredLogs` — listed as the step's `availableLogs` / `logSources`, each readable alone by `logId`       | The step's log viewer has only the invocation log, so a container's output is unreachable even though the pipeline is writing it.          |
| **Sub-process status** | `registeredSubExecutions` locators, plus the sub-state-machine definition and execution history at read time | The execution view cannot report what the sub-process is doing, or which stage of it failed, because it does not know the resource exists. |

The logs a step shows come from all three sources merged and sorted by timestamp — the pipeline's own Lambda
log group, any group reported through `registeredLogs`, and the sub-process history — and every registered
source is listed with a `logId` so a client can read it alone. Stage status is never stored: the execution
details route derives it, when asked, from the registered sub-state-machine's definition and history. See
[`GET /workflows/executions/{executionId}/details`](../api/workflows.md#get-execution-details) for the
`availableLogs` and `subExecutions` shape and
[`GET /workflows/executions/{executionId}/logs`](../api/workflows.md#get-execution-logs) for `logSources`,
`subProcessEvents`, and `sfnHistoryEvents`.

:::info[Stopping is type-aware; recording is not]
Registration accepts any `resourceType`, but only the types VAMS has a stop API for are actually stopped: a
Step Functions execution (`stepFunctionsExecution`), an AWS Batch job (`batchJob`), an AWS Deadline Cloud
farm job (`deadlineCloudJob`), an Amazon SageMaker training job (`sageMakerTrainingJob`, located by
`trainingJobArn`; VAMS stops it by the job name parsed from the ARN), and an Amazon SageMaker pipeline
execution (`sageMakerPipelineExecution`, located by `pipelineExecutionArn`). The two SageMaker types are
stopped and described in the deployment's own account and Region; a bridge that owns them elsewhere
registers them for display and stops them itself. A registered Deadline Cloud or SageMaker job is also
reported with its live status in the execution details, and a Deadline Cloud job's session logs appear as
one of the step's log sources. Any other type is stored and reported back as left running rather than
dropped: each sub-process in the execution details carries `abortable`, and the abort response lists the
ones VAMS could not stop under `notAbortable` beside the free-text `warnings`.

Stopping runs on both of the routes that end a run early. An abort names what it could not stop in the API
response; a workflow failure stops each in-flight pipeline's sub-processes before stamping its row terminal,
and records what was left running on that pipeline's log row.

That distinction is deliberate — it means registering a resource is always worth doing. A type VAMS cannot
stop becomes visible in the execution view and the abort result immediately, and gains automatic stop and
status handling when support is added, with no change to the pipeline.
:::

:::tip[AWS Batch: which integration submits the job matters]
When a nested state machine submits its Batch job through the Step Functions `.sync` integration
(`IntegrationPattern.RUN_JOB`), Step Functions owns the job's lifecycle — registering the sub-execution is
sufficient, because stopping it stops the job.

When the pipeline submits the job itself (for example from a Lambda under `WAIT_FOR_TASK_TOKEN`), nothing
stops the job when the state machine stops. Register it explicitly:

```python
"subExecution": {"resourceType": "batchJob", "jobId": response["jobId"]}
```

The pipeline's role needs `batch:TerminateJob` for the abort to succeed. This is the difference between an
abort that stops a long-running GPU job and one that leaves it running for hours.
:::

## Per-type envelopes

### AWS Lambda

The body arrives as the Lambda event payload. `waitForCallback` may be disabled (synchronous) or
enabled (task-token callback).

```python
def lambda_handler(event, context):
    data = json.loads(event["body"]) if isinstance(event.get("body"), str) else event["body"]
    task_token = data.get("TaskToken")          # present only when callback is enabled
    resolved = manifestHelper.resolve_pipeline_inputs(data, s3_client)
```

### Amazon SQS

The body is the message body. An external consumer polls the queue, processes the work, and calls back:

```json
{
    "executionType": "SQS",
    "waitForCallback": "Enabled",
    "sqs": { "queueUrl": "https://sqs.us-east-1.amazonaws.com/123456789012/my-queue" }
}
```

### Amazon EventBridge

The body is the event `Detail`, published to the configured bus with the configured source and detail
type. This suits loosely coupled and cross-account integrations:

```json
{
    "executionType": "EventBridge",
    "waitForCallback": "Enabled",
    "eventBridge": {
        "busArn": "arn:aws:events:us-east-1:123456789012:event-bus/my-bus",
        "source": "vams.pipeline",
        "detailType": "PipelineExecution"
    }
}
```

When `detailType` is omitted, the pipeline id is used instead.

### AWS Deadline Cloud

Deadline Cloud submits a job to a farm queue and always waits for the callback. The body cannot be
passed as a single object, because Deadline caps a string job parameter at **1024 characters** and the
body is a multi-KB JSON object. Instead, **each body field becomes its own string-typed OpenJD job
parameter**, named `Vams` followed by the field name with its first letter capitalized:

| Body field                             | OpenJD job parameter                       |
| -------------------------------------- | ------------------------------------------ |
| `workflowDatabaseId`                   | `VamsWorkflowDatabaseId`                   |
| `workflowId`                           | `VamsWorkflowId`                           |
| `workflowExecutionId`                  | `VamsWorkflowExecutionId`                  |
| `workflowExecutionS3InputOutputBucket` | `VamsWorkflowExecutionS3InputOutputBucket` |
| `executingUserName`                    | `VamsExecutingUserName`                    |
| `inputManifestS3Location`              | `VamsInputManifestS3Location`              |
| `inputConfigurationS3Location`         | `VamsInputConfigurationS3Location`         |
| `TaskToken`                            | `VamsTaskToken`                            |
| `pipelineExecutionId`                  | `VamsPipelineExecutionId`                  |

`executingRequestContext` is **not** forwarded -- it carries the same value as `executingUserName`, which is already passed as `VamsExecutingUserName`.

:::danger[The OpenJD template must declare every reserved parameter]
`createJob` validates the submitted parameters against the registered job template. A template missing
any reserved `Vams*` parameter fails OpenJD validation and the job is never submitted. Declare all of
them as `type: STRING` in the template's `parameterDefinitions`, including any the job does not read.
:::

```json
{
    "executionType": "DeadlineCloud",
    "waitForCallback": "Enabled",
    "deadlineCloud": { "farmId": "farm-...", "queueId": "queue-..." }
}
```

The job reads the manifest from `VamsInputManifestS3Location` and calls `SendTaskSuccess` or
`SendTaskFailure` with `VamsTaskToken`. The `DeadlineCloud` execution type is available only when the
deployment sets `app.pipelines.deadlineCloudExecutionTypeEnabled`, and is unavailable in the AWS
GovCloud and European Sovereign Cloud partitions.

## Externally owned pipelines (bridge pattern)

A pipeline whose compute, orchestration, and account are not VAMS's own — a training stack in a separate
account, a scheduler that is not AWS Step Functions, a platform team's shared job runner — takes part in
VAMS executions through a **bridge**: a small stack the pipeline's owner deploys that receives the VAMS
execution body, runs the work on its own side, reports back, and registers what it started. VAMS supplies
the integration surface the bridge needs as deployment configuration and SSM parameters; the bridge owns
everything else. Two shapes are in use, and both end in the same contract.

-   **Relay bus.** The pipeline is registered with the `EventBridge` execution type and an event bus the
    bridge owns as its target. The shared workflow role puts the execution body on that bus; a rule on the
    bridge side starts the owner's orchestration. This is the shape to prefer when the bridge already has an
    event-driven entry point, because VAMS calls nothing in the bridge account but `events:PutEvents`.
-   **Adapter function.** The pipeline is registered with the `Lambda` (asynchronous) or `SQS` execution type
    and a function or queue the bridge owns as its target. The adapter translates the VAMS body into the
    owner's job submission. This is the shape for an orchestrator that has no EventBridge entry point.

Either way the pipeline is an ordinary VAMS pipeline: asynchronous, with `waitForCallback` enabled, bound
to a target outside the deployment. What follows is the VAMS half of the arrangement.

### Deploy-time discovery

A bridge stack resolves everything it needs to know about the VAMS deployment from SSM Parameter Store at
its own deploy time, so neither side hard-codes the other's names. The prefix is the VAMS core stack's
`ResourceNamesSSMParamPrefixOutput` output (`/<name>-<baseStackName>-<region>/resourceNames`), and the keys are:

| Parameter                                      | Value                                                                                                               |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `integration/orchestrationBusArn`              | The orchestration bus registration events are published to                                                          |
| `integration/orchestrationEventSourcePrefix`   | The deployment's event source prefix (`<name>.<baseStackName>-<region>`)                                            |
| `integration/workflowExecutionRoleArn`         | The shared workflow state-machine role, the principal that invokes the target and whose callbacks the bridge trusts |
| `lambdaFunctions/importGlobalPipelineWorkflow` | The `vamsSchema` import function the bridge invokes to register its pipeline and workflow                           |
| `s3Buckets/artefacts`                          | The artefacts bucket a `vamsSchema` bundle is uploaded to before import                                             |

```typescript
const prefix = "/<name>-<baseStackName>-<region>/resourceNames";
const busArn = ssm.StringParameter.valueForStringParameter(
    this,
    `${prefix}/integration/orchestrationBusArn`
);
const importFn = ssm.StringParameter.valueForStringParameter(
    this,
    `${prefix}/lambdaFunctions/importGlobalPipelineWorkflow`
);
```

The bridge's deployment role needs `ssm:GetParameter` on those names (and, for a cross-account bridge, a
resource policy on the parameters or a role in the VAMS account to read them through).

### The execution body and the callback

The bridge receives the same body every asynchronous pipeline receives — the manifest location, the input
and output prefixes, the `TaskToken`, and the pipeline's `systemConfig` and configuration — described in
[The pipeline input contract](#the-pipeline-input-contract) and the [per-type envelopes](#per-type-envelopes).
It reads the manifest with the `manifestHelper`, writes its outputs under the output prefixes, and ends the
run with `SendTaskSuccess` or `SendTaskFailure` on the token, as in [Callbacks](#callbacks). A long-running
job keeps the token alive with `SendTaskHeartbeat` at an interval shorter than the pipeline's
`taskHeartbeatTimeout`; `taskTimeout` bounds the whole step. Both values come from the pipeline definition
the bridge registers, so the bridge chooses bounds that match its own job lengths.

The heartbeat is also how the bridge learns about an abort. When a VAMS execution is aborted, the parent
state machine stops and the task token is invalidated; the next `SendTaskHeartbeat` (or callback) is
rejected with `TaskTimedOut`. A bridge treats that rejection as the signal to stop its own job, since VAMS
cannot reach compute it does not own (see [What VAMS can stop](#registration-and-what-vams-can-stop)).

### Two roles, no keys

The bridge's calls into the VAMS account are made by IAM roles the bridge owns, and VAMS's calls into the
bridge account are made by the shared workflow role. No access key is created or exchanged in either
direction.

-   The **runner role** (the bridge's orchestration) publishes registration events to the orchestration
    bus. It needs `events:PutEvents` in its own identity policy, and the VAMS deployment must list it under
    `app.pipelines.externalPipelineBridges` (below) for the bus to accept the call.
-   The **control role** (the identity the bridge uses for `SendTaskHeartbeat`, `SendTaskSuccess`, and
    `SendTaskFailure`) lives in the VAMS account or is trusted there. Its trust policy names the runner role
    exactly and requires an `sts:ExternalId`; the VAMS workflow role is the role whose executions hold the
    token, so the control role needs `states:SendTask*` on that deployment's state machines.

```json
{
    "Effect": "Allow",
    "Principal": { "AWS": "arn:aws:iam::<BRIDGE_ACCOUNT_ID>:role/my-bridge-runner" },
    "Action": "sts:AssumeRole",
    "Condition": { "StringEquals": { "sts:ExternalId": "<EXTERNAL_ID>" } }
}
```

### Registering what the bridge started

A bridge registers its sub-processes and log sources exactly as a built-in pipeline does — one
`pipeline.execution.register` event per resource on the orchestration bus, with `Source` set to the
deployment's event source prefix followed by `.pipeline.<pipelineExecutionId>` — see
[Registering sub-processes and logs](#registering-sub-processes-and-logs). The `resourceType` it reports is
its own: a `slurmJob`, a `kubernetesJob`, a `sageMakerTrainingJob`. The locator keys VAMS stores include
`trainingJobArn` and `pipelineExecutionArn` for the two SageMaker types, `jobId` and a generic `arn` for
anything else, and `label` and `stageName` for display.

The bus accepts the event only from a principal the deployment has allowed. `app.pipelines.externalPipelineBridges`
lists each bridge's account and the role ARN pattern permitted to publish; the deployment adds one
`events:PutEvents` statement per entry to the bus resource policy, granted to the bridge account under an
`aws:PrincipalArn` condition on the pattern. The statement is further conditioned on `events:detail-type`
(exactly `pipeline.execution.register`) and `events:source` (`<prefix>.execution.*.pipeline.*`), so a
listed role may only put registration events on an execution's own source -- nothing else on the bus,
and in particular not the deployment's `asset.file.uploaded` trigger events. A role outside the pattern,
or an event outside those conditions, is denied at `PutEvents`.

VAMS trusts a listed bridge role to register only resources it owns: the registration handler validates
the shape of each locator (an ARN, a job id) and that the source names the pipeline execution the detail
claims, not that the resource belongs to the bridge. A same-account `sageMakerTrainingJob` or
`sageMakerPipelineExecution` it registers is what VAMS stops on abort, so the role pattern is the
boundary -- list only roles whose registrations you would act on.

```json
"externalPipelineBridges": [
    {
        "accountId": "<BRIDGE_ACCOUNT_ID>",
        "roleArnPattern": "arn:aws:iam::<BRIDGE_ACCOUNT_ID>:role/my-bridge-*"
    }
]
```

### Registration and what VAMS can stop

A registered sub-process of a type VAMS has a stop API for — a Step Functions execution, an AWS Batch job, a
Deadline Cloud job, a same-account SageMaker training job or pipeline execution — is stopped when the
execution is aborted. A bridge's own compute is usually not one of those: VAMS records it, shows it in the
execution view by its label and stage with `abortable: false` and the note that an abort leaves it running,
and lists it under `notAbortable` in the abort response. Stopping it is the bridge's job, triggered by the
rejected heartbeat. A bridge that runs a SageMaker job in the VAMS account itself may register it as
`sageMakerTrainingJob` or `sageMakerPipelineExecution` and let VAMS stop it. The execution view and the abort response name a registered resource by its id or the final segment of its ARN; the ARN itself stays on the registration row and is used only for the stop and describe calls.

### Letting the workflow reach the bridge

The shared workflow role invokes only targets in the deployment's own account whose names match the
deployment's `name` (see [Pipeline execution types](#pipeline-execution-types)). A bridge's bus, queue, or
function is in another account, so each one the workflow may call is listed, by exact ARN, under the
bridge's `invokeTargets`; the deployment adds those ARNs verbatim to the role. No wildcard is accepted. The
bridge-side resource also needs its own resource policy allowing the workflow role (the
`integration/workflowExecutionRoleArn` value) to put events, send messages, or invoke, as appropriate.

```json
"invokeTargets": [
    "arn:aws:events:us-east-1:<BRIDGE_ACCOUNT_ID>:event-bus/my-bridge",
    "arn:aws:lambda:us-east-1:<BRIDGE_ACCOUNT_ID>:function:my-bridge-adapter"
]
```

### Logs the execution view can read

A registered log group is readable from the execution logs API only when its name is covered by
`app.pipelines.executionLogReadPrefixes`, the allow-list the execution service's log-read grant is built
from. The default covers the groups the built-in pipelines write to; a bridge that logs to its own group
under `/aws/` — `/aws/vendedlogs/Pipelines/my-bridge`, say, which the default prefix already covers, or
`/aws/vendedlogs/my-bridge-runner`, which it does not — gets that group added to the list by the VAMS
operator. Every entry must be under `/aws/`; `*`, `/`, and service-wide patterns such as
`/aws/vendedlogs/*` are rejected at `cdk synth`. A group that is registered but not covered is reported as
`denied` in the logs response rather than failing the request. A log group in the bridge's own account is
recorded and listed but not readable from the VAMS deployment.

### Registering the pipeline itself

A bridge registers its pipeline and workflow the way [an external solution does](#external-pipelines-registering-outside-the-vams-cdk-solution):
it uploads its `vamsSchema/` bundle to the artefacts bucket (`s3Buckets/artefacts`) and invokes the
import function named by `lambdaFunctions/importGlobalPipelineWorkflow` with the bundle's `bundleS3Keys`
(or a small `inlineBundle`), passing its own target as the resource override — `eventBridgeBusArn` for a
relay bus, `sqsQueueUrl` or `lambdaName` for an adapter. The import is idempotent, so the bridge
re-registers on each of its own deployments. From then on the pipeline appears in VAMS like any other, is
referenced by workflows, and runs under the same two-tier authorization.

## Registration with the vamsSchema bundle

Deploying a pipeline's AWS resources does not make it usable. A pipeline becomes selectable in VAMS —
with its configuration templates and a runnable workflow — only once it is **registered** into the
pipeline and workflow tables. Registration is driven by a `vamsSchema/` bundle: a set of static JSON
files describing the pipeline, its workflow, and its optional templates.

```
backendPipelines/{useCase}/{name}/vamsSchema/
    pipeline.json                  # required
    workflow.json                  # one workflow for the pipeline
    templates/{templateId}.json    # optional -- one file per configuration template
```

Templates are read from the top level of `templates/` only. A subdirectory under `templates/` is
ignored, so a template file placed inside one registers nothing.

A pipeline that ships several model or mode variants gives each variant its own bundle directory, and
each is registered separately:

```
backendPipelines/{useCase}/{name}/vamsSchema/{variant}/
    pipeline.json
    workflow.json
    templates/{templateId}.json
```

Registration is idempotent. Re-deploying overwrites the existing definition and clears the archived
flag, so a redeploy neither duplicates a pipeline nor leaves a previously archived one hidden.

Re-registration runs only when the registration's inputs change. The registration resource carries a
content hash of the `vamsSchema/` bundle files, the override values injected at deploy time (resource
and id overrides), and the auto-trigger setting, so a deployment that changes none of these leaves the
registered definition untouched.

:::warning[An edit to a built-in is reverted the next time it re-registers]
The bundle is the source of truth for a registered built-in pipeline. Changing one through the web
interface, the API, or the CLI — renaming it, retuning its `systemConfig`, or archiving it — is
overwritten the next time the pipeline re-registers: after a change to its bundle, to an override
value, or to its auto-trigger setting. To customize a
built-in durably, either edit its `vamsSchema/` files so the bundle carries the change, or create a
separate pipeline of your own rather than editing the built-in in place.
:::

### Marking a bundle as system

A bundle can declare its pipeline and workflow **system** records by setting `"isSystem": true` in
`pipeline.json` and in `workflow.json`. The API then holds them read-only except for their `enabled`
switches, the `enabled` switch of the workflow's triggers, and the `configBody`, `tagSchema`, and
`webFormJson` of the pipeline's templates, so an operator cannot make an edit the next registration
would revert. The rules and the refusal messages are in
[System pipelines](../concepts/pipelines-and-workflows.md#system-pipelines).

-   **The value must be a JSON boolean.** Any other value, including the strings `"true"` and
    `"false"`, fails the registration with a message naming the key. An absent or `null` key reads as
    `false`.
-   **The bundle is authoritative.** Every registration writes the bundle's value, so a bundle that
    drops the key, or sets it to `false`, makes its records ordinary and editable again on its next
    registration.
-   **Templates and triggers carry no flag of their own.** They follow their pipeline and workflow; an
    `isSystem` key in a template file or a trigger is an unknown key and is logged.
-   **Only the import function can set the flag.** An API request that sends `isSystem` creates or
    updates an ordinary record. Any principal allowed to invoke the import function can register system
    records: in a deployment that is the registration custom resources and any external pipeline bridge
    stack you granted `lambda:InvokeFunction` on it. Grant that permission only to deployments you
    trust to own their records.

### pipeline.json

The bundle contains no account identifiers or ARNs. The execution target is injected at deploy time
according to `executionConfig.executionType`, so the same file works in any account, Region, and
partition. Include the block for the execution type with its resource fields left empty:

```json
{
    "pipelineName": "3D Basic Conversion",
    "category": "Conversion",
    "description": "Convert between 3D mesh formats.",
    "executionConfig": {
        "executionType": "Lambda",
        "waitForCallback": "Disabled",
        "taskTimeout": "900",
        "lambda": {}
    },
    "systemConfig": {
        "inputFileArity": "one",
        "assetScope": { "wholeAsset": false },
        "metadataInputs": {
            "assetMetadata": false,
            "fileMetadata": false,
            "fileAttributes": false,
            "databaseMetadata": false
        },
        "requireTemplate": true,
        "allowCustomTemplateOverride": true,
        "inputFileFilters": { "allow": ["*.stl", "*.obj", "*.glb"], "exclude": [] }
    }
}
```

`systemConfig` is the admin-only contract that governs how the pipeline may be run:

| Field                         | Purpose                                                                                                                                                                                                                                                                                                                                |
| ----------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inputFileArity`              | `one`, `multi`, or `none`. `none` is a results-only or generate-from-nothing pipeline.                                                                                                                                                                                                                                                 |
| `assetScope`                  | Whether the pipeline receives a whole asset or individual files.                                                                                                                                                                                                                                                                       |
| `metadataInputs`              | Which metadata the pipeline is given (asset metadata, file metadata, file attributes, database metadata), each defaulting to `true`, plus the opt-in `assetFileMetadata` and `metadataSchema` sections, defaulting to `false` (see [Opt-in sections](#opt-in-sections-per-file-records-for-whole-asset-runs-and-the-metadata-schema)). |
| `requireTemplate`             | Whether a configuration template must be resolved before the pipeline can run.                                                                                                                                                                                                                                                         |
| `allowCustomTemplateOverride` | Whether a caller may supply a custom configuration body at run time.                                                                                                                                                                                                                                                                   |
| `inputFileFilters`            | Glob patterns for the file types the pipeline accepts.                                                                                                                                                                                                                                                                                 |

**Declare only what differs from the defaults.** Registration completes the block before storing it: every
field the bundle omits is filled with its documented default, and nested maps such as `assetScope` and
`metadataInputs` are filled key by key, so naming one rule does not drop its siblings. The stored record
replaces `systemConfig` wholesale rather than merging into it. This is also what keeps a newly added
`systemConfig` field from changing the meaning of bundles written before it existed.

#### What a bundle must declare

A bundle written against an earlier version of VAMS keeps registering, so an external solution that
pins a bundle shape does not have to track every field VAMS adds. Two properties make that hold:

-   **Two fields are required in `pipeline.json` — `pipeline.pipelineId` and `pipeline.pipelineName`.**
    Everything else in that file is optional, including the whole `systemConfig` block and the whole
    `executionConfig` block, so a bundle declaring only those two registers a pipeline whose every
    setting is the documented default. `pipelineId` may instead be supplied as a deploy-time id
    override, which is how the VAMS CDK names its built-ins. A `workflow` needs only `workflowId` and
    `workflowName`, a template only `templateId` and `templateName`, and a trigger only `triggerType`.
    `templates/` is optional. The importer also accepts a bundle with no workflow, but the
    `VamsSchemaRegistration` construct requires `workflow.json` on disk and fails synth without it — a
    pipeline is launchable only through a workflow, so ship one.
-   **Unknown fields are ignored rather than rejected.** A bundle carrying a field a given VAMS version
    does not recognize — because it was written for a newer one — still registers. Fields inside
    `systemConfig` are preserved on the stored record; fields elsewhere in the bundle are dropped. A
    bundle declaring a higher `schemaVersion` is likewise accepted, since records read their version
    with a default rather than matching it exactly.

The exception is a value that is present but invalid: an unknown key inside `metadataInputs`,
`assetScope`, or `inputFileFilters`, an `inputFileArity` outside `none | one | multi`, or a
match-everything exclude pattern is rejected at import, because silently ignoring one would leave a
pipeline running under a filter or scope its author did not write.

These points determine whether a registered pipeline is actually usable:

-   **`inputFileFilters.allow` must match the file types the pipeline handles.** These patterns are what
    the execute API and the file-upload trigger match against. A missing extension makes the pipeline
    unselectable for that file type without producing an error.

    An omitted, empty, or `*` allow list means **any file**, deferring the decision to the rest of the
    chain (workflow, then pipeline, then the chosen template's overrides). An omitted exclude list
    excludes nothing. A filter only ever narrows eligibility — it can never re-admit a file something
    upstream rejected. A match-everything pattern (`*`, `**`, `*.*`, `/*`, `/**`) in an **exclude** list
    is rejected on save at every level, including triggers: exclude is applied last, so it would remove
    every file. Leave the list empty to exclude nothing.

    Extension patterns do not reach a whole-asset (`/`) or folder (`/folder/`) selection, which names a
    container rather than a file: the `*.ext` and `.ext` forms are dropped from both lists for such a
    selection, and `assetScope` decides it instead. A pipeline that processes one file at a time
    therefore sets `assetScope.wholeAssetAllowed` and `assetScope.folderAllowed` to `false`. The
    built-in single-file pipelines declare `wholeAsset: false`, the registration shorthand for
    `wholeAssetAllowed`, and their workflows do not allow folder selections. An `allow` list of
    `*.stl` alone does not keep a whole-asset selection out, and the pipeline receives the whole
    asset.

-   **A template can raise the pipeline's input requirements.** When one pipeline supports several modes
    that consume different inputs, set the pipeline's `inputFileArity` to the **lowest** value any of its
    templates needs — usually `none` — and let each template raise it through its `overrides`, which may
    set `inputFileArity`, `assetScope`, `metadataInputs`, and `inputFileFilters` (validated on save;
    unknown keys and invalid arity values are rejected rather than silently ignored at execute time).

    A text-to-video template then needs no input file while an image-to-video template on the same
    pipeline requires one. This keeps one pipeline per **model** rather than one per mode, and the execute
    form asks for a file only when the chosen template consumes one.

-   **A `requireTemplate` pipeline needs a default template.** Execution auto-selects the pipeline's
    default template; without one, every caller must name a `templateId` explicitly. A bundle shipping
    exactly one template has it promoted to the default automatically. With two or more templates the
    choice is ambiguous, so mark the intended one with `"isDefault": true` in its template file.
-   **`inputFileArity: "none"` takes its asset identity from the output target.** There are no input
    files, so `assetId` and `databaseId` are resolved from the execution's `outputAssetId` and
    `outputDatabaseId`.
-   **Confirm the registration landed.** A malformed bundle can fail to import while the deployment
    still reports success. Verify with the CLI after deploying:

    ```bash
    vamscli pipeline get -d GLOBAL -p {pipelineId} --json-output
    vamscli pipeline template list -d GLOBAL -p {pipelineId}
    ```

    `assetScope` accepts two vocabularies: the shorthand `{"wholeAsset": true|false}` and the canonical
    four `*Allowed` keys. Both are valid, so a bundle written either way imports — but a malformed value
    can fail the import while the deployment still exits successfully, which is why the check above
    matters.

### workflow.json

A bundle may ship one runnable workflow for its pipeline. Its `systemConfig` is the gate an execution
is checked against, and it is authored rather than derived from the pipeline:

```json
{
    "workflowName": "3D Gaussian Splat Toolbox",
    "category": "3D Reconstruction",
    "description": "Process images and videos into 3D splats.",
    "systemConfig": {
        "inputFileArity": "one",
        "assetScope": { "singleAssetOnly": true, "wholeAssetAllowed": false },
        "inputFileFilters": { "allow": ["*.zip", "*.mov", "*.mp4"], "exclude": [] },
        "outputTarget": { "locationType": "asset", "allowOverride": false },
        "allowWorkflowTriggerChaining": false,
        "defaultOutputFileBaseExecutionPathExtension": "/{{executionId}}/"
    }
}
```

-   **`inputFileArity` is authored, not inherited.** Templates are chosen per execution, so set it to the
    **maximum** any pipeline/template combination in the workflow can require. A lower value rejects a
    selection a template would have accepted.

-   **The workflow's `inputFileFilters` are applied before the pipelines'.** The selected files are
    narrowed by the workflow first, and the first step is then judged against what survived. A workflow
    whose filters exclude a type its first step requires can never satisfy that step — the API rejects
    such an execution, and the workflow editor warns while saving. From the second step on, a step
    receives the selected files plus every file the earlier steps wrote, narrowed by its own filters
    when the run reaches it, so a later step may accept only the type an earlier step produces. A
    single-file later step whose filters admit both the selected type and an earlier step's output type
    is handed two files and fails at that step; the workflow editor warns about it while saving. When
    two or more selected files already pass a single-file later step's filters, the API rejects the
    execution at launch.

-   **`outputTarget`** is `{ "locationType": "asset" | "none", "allowOverride": boolean }` and decides
    where a run writes. `asset` (the default) writes the run's output files and metadata to a VAMS asset.
    `none` is **results-only**: the run writes no asset files or metadata and records only results text
    and logs against the execution — an analysis workflow that emits a report rather than a file. A
    results-only workflow may still take input files, so its `inputFileArity` can be any of `none`, `one`
    or `multi`. `allowOverride` gates redirecting the destination at execute time: with one input asset
    the output is locked to that asset unless override is allowed.

    :::warning[`locationType: "asset"` with `inputFileArity: "none"` needs `allowOverride: true`]
    A run that selects no input file has no input asset to lock its output to, so a destination has to be
    choosable per execution. Registration runs the same validation as the API and **fails the deployment**
    on a bundle declaring `asset` + `none` + `allowOverride: false`, rather than storing a workflow whose
    every execution would fail. Author it as results-only (`"locationType": "none"`) or as
    `{"locationType": "asset", "allowOverride": true}`.
    :::

    See [Output target](../api/workflows.md#output-target) for the full override semantics.

-   **`allowWorkflowTriggerChaining`** (default `false`) lets another workflow's _output_ fire this
    workflow's triggers — how a preview or metadata workflow runs on a conversion's result. A workflow
    never fires on output it wrote itself whatever the value, so it cannot loop on its own files, and a
    chained file must still match the trigger's own `inputFileFilters`.

-   **`defaultOutputFileBaseExecutionPathExtension`** supplies the output path prefix when an execution
    names none. It is stored **unresolved**, so its `{{tag}}` placeholders resolve per run: one stored
    `/{{executionId}}/` gives every execution its own output folder. The prefix is inserted immediately
    before each output file's own name, so a container's own output folder structure is preserved.

    :::warning[Do not create a per-job folder inside the container]
    The workflow prefix is what separates one run's output from another's. A container that also creates
    its own per-job folder adds a stray level inside every asset.
    :::

A workflow may not list the same pipeline twice — see
[Specified pipelines](../concepts/pipelines-and-workflows.md#specified-pipelines). Ship two pipelines
sharing a container image when one model needs two modes in a single workflow.

### Built-in pipelines: registration through the CDK

For a pipeline deployed as part of the VAMS solution, the `VamsSchemaRegistration` construct handles
registration. It uploads the bundle to the artefacts bucket and invokes the import function through a
custom resource during deployment, passing the deploy-time resolved resource values:

```typescript
new VamsSchemaRegistration(this, "MyPipelineSchema", {
    importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
    artefactsBucket: props.storageResources.s3.artefactsBucket,
    vamsSchemaDir: path.join(
        __dirname,
        "../../../../../backendPipelines/{useCase}/{name}/vamsSchema"
    ),
    resourceOverrides: { lambdaName: myPipelineFunction.functionName },
    idOverrides: { pipelineId: "my-pipeline", workflowId: "my-pipeline" },
});
```

`resourceOverrides` is a **flat** map of deploy-time resolved values, keyed by the execution type's
override name — `lambdaName`, `sqsQueueUrl`, `eventBridgeBusArn` / `eventBridgeSource` /
`eventBridgeDetailType`, or `deadlineFarmId` / `deadlineQueueId` / `deadlineStorageProfileId`. The
importer reads only these flat keys; a nested object is ignored and the pipeline registers with an
empty resource identifier, so every execution of it fails at the invoke state.

A deployment can register a bundle with a different execution config than the one in its
`pipeline.json` by passing `executionConfigOverrides` to `VamsSchemaRegistration`. It takes any of
`waitForCallback` (`"Enabled"` or `"Disabled"`), `taskTimeout` and `taskHeartbeatTimeout` (seconds; `""`
clears the value, so the pipeline has no heartbeat and a `taskTimeout` of 24 hours) and `lambdaName` (the Lambda invoke target; Lambda execution type only), and each
value replaces the bundle's own. Setting `waitForCallback` to `"Enabled"` is only safe when the target
Lambda reports back with the task token it receives (`SendTaskSuccess` or `SendTaskFailure`); otherwise
every run waits until `taskTimeout` and then fails. Leave the property out and the registration is exactly what it was.
A malformed value, such as an unknown key or a `waitForCallback` other than `Enabled` or `Disabled`,
fails the registration before anything is written. When a value changes the state machines a pipeline
produces (`waitForCallback`, `taskTimeout`, `taskHeartbeatTimeout`, `lambdaName`), VAMS redeploys every
workflow that uses the pipeline, including custom workflows. Executions already running finish on the
definition they started with.

Set `autoRegisterWithVAMS` to `true` in the pipeline's configuration to enable registration. To also
create a file-upload trigger on the registered workflow, a pipeline uses one of two configuration
fields, depending on which the pipeline's construct reads:

-   `autoRegisterAutoTriggerOnFileUpload` (boolean) — enables the trigger directly.
-   `autoTriggerOnFileExtensionsUpload` (string) — a legacy comma-separated extension list, used by the
    NVIDIA Cosmos and Cosmos 3 pipelines. Only whether the value is **non-empty** is significant: it
    switches the trigger on. The extensions themselves are not used for matching.

:::note[Trigger matching comes from inputFileFilters]
Whichever field enables the trigger, matching is performed with the workflow's `inputFileFilters`
globs — not with an extension list in the configuration. Setting
`autoTriggerOnFileExtensionsUpload` to `".jpg,.png"` on a pipeline whose filters allow only `*.mp4`
enables the trigger but never matches a `.jpg` upload. Keep `inputFileFilters` authoritative and use
the configuration field only as the on/off switch.
:::

### External pipelines: registering outside the VAMS CDK solution

A pipeline can be deployed and operated entirely outside the VAMS solution — in a separate stack, a
separate account, or by a third party — and still register itself with VAMS. The import path is the
same one the CDK uses; only the caller differs.

Two options are available:

1.  **Call the pipeline and workflow APIs directly.** Create the pipeline, its templates, and its
    workflow through the standard endpoints, supplying your own resource identifiers in
    `executionConfig` (for example the Lambda function name, Amazon SQS queue URL, or Amazon
    EventBridge bus ARN that your solution owns). This is the most direct route and needs no VAMS
    deployment artifacts:

    ```bash
    vamscli pipeline create -d GLOBAL -p my-external-pipeline -n "My External Pipeline" \
        --execution-config '{"executionType":"SQS","sqs":{"queueUrl":"https://sqs.../my-queue"}}' \
        --system-config '{"inputFileArity":"one","requireTemplate":false,
                          "inputFileFilters":{"allow":["*.glb"],"exclude":[]}}'
    vamscli workflow create -d GLOBAL -w my-external-workflow -n "My External Workflow" \
        --pipeline GLOBAL:my-external-pipeline
    ```

2.  **Invoke the import function with a vamsSchema bundle.** The import function accepts the same
    bundle structure the built-in pipelines use, so an external solution can keep its pipeline
    definition as versioned JSON and register it idempotently on each of its own deployments. Because
    the schema files carry no ARNs, supply your resource identifiers as the resource overrides. This
    requires permission to invoke the import function in the target VAMS deployment.

Because registration is idempotent in both cases, an external solution may safely re-register on every
deployment to keep its definition current.

An externally registered pipeline is a normal VAMS pipeline: it appears in the pipelines list, can be
referenced by workflows, honors the same `systemConfig` contract, and is governed by the same two-tier
authorization. Its execution target simply lives outside the VAMS stack. For asynchronous types, the
pipeline is responsible for calling `SendTaskSuccess` or `SendTaskFailure` with the task token when
`waitForCallback` is enabled, exactly as a built-in pipeline does.

## Input-configuration template tags

A pipeline's input configuration (the configuration body of the template the run uses, or a per-run override of it) may contain `{{tagName}}` template tags. VAMS substitutes these tags with values from the running execution before the pipeline receives its configuration, so a pipeline can ship a fixed configuration file with placeholders instead of building it field-by-field. Tags are replaced **per pipeline run**, and — in a multi-pipeline workflow — **per pipeline step**, so each step's tags reflect its own inputs.

Two kinds of tag resolve in a configuration body, and the difference is who supplies the value:

| Tag kind        | Declared in                    | Value comes from                              |
| --------------- | ------------------------------ | --------------------------------------------- |
| **System tags** | Nothing — always available     | The running execution, resolved automatically |
| **User tags**   | The template's own `tagSchema` | The operator, per run, on the execute form    |

The system tags are catalogued under [Available tags](#available-tags) below. User tags are what turn a
pipeline into a form an operator fills in — a generation prompt, a seed, a quality preset, a target
format — and are described in
[Configuration templates and per-run options](#configuration-templates-and-per-run-options).

Substitution operates on the raw configuration text regardless of format, and comes in two forms:

-   **Scalar tags** replace a value inside quotes: `"databaseId": "{{firstAssetFileDatabaseId}}"`.
-   **Array / object tags** replace a JSON value without quotes: `"files": {{assetFileKeyArray}}`. These are the all-input-file arrays and the metadata-content objects listed below.

A template body whose `configFormat` is `json` is checked against those two shapes when the template is saved, so a scalar tag used as a bare value, or an array/object tag written inside quotes, is rejected with a 400 rather than producing malformed configuration at run time.

```json
{
    "databaseId": "{{firstAssetFileDatabaseId}}",
    "assetId": "{{firstAssetFileAssetId}}",
    "inputFile": "{{firstAssetFileS3Uri}}",
    "allInputKeys": {{assetFileKeyArray}},
    "outputLocation": "{{outputFilesS3Uri}}",
    "runId": "{{executionId}}"
}
```

:::info
A tag that is neither a system tag nor declared in the template's `tagSchema` is passed through unchanged: the pipeline receives the literal `{{tagName}}` text, because the configuration body is the pipeline's to interpret. A typo therefore surfaces as a placeholder in the configuration the pipeline reads rather than as a failed execution — check the configuration body a step ran with (`renderedConfigLocation` on the execution detail) when a value arrives unsubstituted. A recognized tag whose value is not available for a given run (for example a `{{firstAssetFile...}}` tag on a run with no input files) resolves to an empty value rather than failing.
:::

### Available tags

**Execution and pipeline identity:** `{{executionId}}`, `{{workflowId}}`, `{{workflowDatabaseId}}`, `{{triggerType}}`, `{{executingUserName}}`, `{{pipelineExecutionId}}`, `{{pipelineId}}` / `{{pipelineName}}`, `{{pipelineDatabaseId}}`, `{{jobName}}`.

`{{jobName}}` is a per-run name for the step: the step's generated job name joined to its `{{pipelineExecutionId}}`, at most 80 characters of letters, numbers, hyphens, and underscores. It differs on every execution and for every step of one execution, and is the same everywhere it renders within one step, so a template can use it to name a per-run resource such as an AWS Batch job or an AWS Step Functions execution. An Amazon SageMaker job name allows at most 63 characters, so build one from `{{pipelineExecutionId}}` instead.

**Timestamps:** `{{jobStartTimestamp}}`, `{{jobStartTimestampUnix}}`, `{{jobStartDate}}`, `{{executionStartTimestamp}}`.

**First input file** (`{{firstAssetFile...}}`): `DatabaseId`, `AssetId`, `AssetBucket`, `AssetRootS3Key`, `RelativePath`, `Key`, `VersionId`, `AuxPreviewPrefix`, `S3Uri`, `AuxPreviewS3Uri`, `FileName`, `FileNameNoExt`, `FileExtension`.

**All input files (arrays):** `{{assetFileKeyArray}}`, `{{assetFileRelativePathArray}}`, `{{assetFileS3UriArray}}`, `{{assetFileVersionIdArray}}`, `{{assetFileObjectArray}}`, `{{assetFileAssetIdArray}}`, `{{assetFileUniqueAssetIdArray}}`, `{{assetFileDatabaseIdArray}}`, `{{assetFileUniqueDatabaseIdArray}}`, `{{assetFileCount}}`.

**Output and auxiliary locations:** `{{outputBucket}}`, `{{outputFilesPrefix}}` / `{{outputFilesS3Uri}}`, `{{outputPreviewsPrefix}}` / `{{outputPreviewsS3Uri}}`, `{{outputMetadataPrefix}}` / `{{outputMetadataS3Uri}}`, `{{outputResultsPrefix}}` / `{{outputResultsS3Uri}}`, `{{outputTargetAssetId}}`, `{{outputTargetDatabaseId}}`, `{{outputTargetLocationType}}`, `{{outputTargetAssetRootS3Key}}`, `{{outputFileBaseExecutionPathExtension}}`, `{{auxBucket}}`, `{{auxTempPrefix}}` / `{{auxTempS3Uri}}`, `{{auxPreviewPipelineSuffix}}`.

**Metadata and configuration locations:** `{{inputMetadataS3Location}}`, `{{inputConfigurationS3Location}}`, `{{orchestrationBusArn}}`, `{{orchestrationEventPrefix}}`.

**Metadata content** (inject the asset/file/database metadata directly, as JSON objects): `{{inputMetadataObject}}`, `{{assetMetadataObject}}`, `{{fileMetadataObject}}`, `{{fileAttributesObject}}`, `{{assetDataObject}}`, `{{databaseMetadataObject}}`.

Each of these resolves for the subject the pipeline task is running against: the task's input file supplies the file scopes, and that file's asset supplies the asset scopes. `{{databaseMetadataObject}}` resolves the database of that subject, with one refinement — when a run captured metadata from exactly one database, that database resolves whatever the subject is. This is what makes the tag usable for a run that takes no input file, where there is no asset to resolve a database through. A run that captured several databases resolves the subject's own database, and a database the run did not capture yields an empty object.

**Deadline Cloud** (`{{deadlineFarmId}}`, `{{deadlineQueueId}}`, `{{deadlineStorageProfileId}}`): recognized so a Deadline Cloud job template can reference them today, but they resolve to empty values until a future pipeline configuration supplies the pipeline's farm, queue, and storage profile.

The `{{outputFileBaseExecutionPathExtension}}` value is also itself template-rendered, so an execute request — or a workflow's `systemConfig.defaultOutputFileBaseExecutionPathExtension`, which supplies it when a request does not — can produce a per-run output sub-folder such as `/{{jobName}}/`, `/{{executionId}}/`, or `/{{jobStartDate}}/`. The prefix is inserted immediately before each output file's own name, so the folder structure a container writes below its output prefix is preserved: a container writing `render/thumb.png` under a prefix of `/{{jobName}}/` produces `render/<jobName>/thumb.png` in the asset. Containers should therefore not create their own per-job folder — the workflow's prefix is what separates runs. The prefix resolves once, at launch, with the first step's values, so in a later step `{{outputFileBaseExecutionPathExtension}}` carries the first step's `{{jobName}}`, not that step's own.

:::note
One dynamic tag family is planned but not yet available: `{{metadata_<key>}}`, for looking up an individual metadata field by name. Using it today is rejected with a 400 — unlike an ordinary unrecognized tag, a name under the reserved `metadata_` prefix claims a value no renderer resolves, and the prefix is reserved so a template's own tag key cannot collide with it either. User-defined tags **are** available — they are declared per template rather than on the pipeline definition, as described next.
:::

## Configuration templates and per-run options

A **template** is what gives a pipeline per-run, operator-facing options — a generation prompt, a seed,
an output format, a quality preset — without a code change and without a separate pipeline for each
variation. It pairs a configuration body with a typed declaration of the fields inside it:

-   **`configBody`** — the configuration document delivered to the container, containing `{{tagName}}`
    placeholders.
-   **`tagSchema`** — the typed declaration of those placeholders. VAMS renders it as the fields on the
    execute form and validates a run's values against it.

At launch VAMS substitutes the supplied values, writes the result to the run's configuration object, and
the container reads it exactly as it reads any other configuration. Nothing in the container needs to
know a template was involved.

A template ships in the pipeline's `vamsSchema/templates/{templateId}.json` bundle file, or is created
through the API or the web console.

### Declaring a tag schema

Each entry in `tagSchema` describes one field:

| Field         | Required   | Purpose                                                                                   |
| ------------- | ---------- | ----------------------------------------------------------------------------------------- |
| `tagKey`      | Yes        | The placeholder name. Letters, digits, and underscores only, so `{{tagKey}}` substitutes. |
| `type`        | No         | `string` (default), `integer`, `number`, `boolean`, `string-list`, or `enum`.             |
| `required`    | No         | Defaults to `false`. A required field with no value fails the launch.                     |
| `default`     | No         | Applied when the operator supplies nothing. Must itself be valid for `type`.              |
| `enumValues`  | For `enum` | The allowed values. An `enum` without them is rejected.                                   |
| `label`       | No         | The field's label on the execute form.                                                    |
| `description` | No         | Helper text on the execute form — where units, ranges, and fallbacks belong.              |

An entry may carry only those seven keys. Any other key is rejected when the template is saved rather
than ignored, because a stored definition is read a named key at a time: a misspelled `requried` would
leave the field optional and a differently cased `Type` would leave it a `string`. For a template
shipped in a `vamsSchema` bundle that rejection lands at deploy, as a failed template registration in
the import custom resource's log — check that log rather than the stack's status, which reports success.

```json
{
    "templateId": "text-to-video-720p",
    "templateName": "Text to video (720p)",
    "configFormat": "json",
    "tagSchema": [
        {
            "tagKey": "PROMPT",
            "type": "string",
            "required": true,
            "label": "Prompt",
            "description": "What to generate."
        },
        {
            "tagKey": "SEED",
            "type": "integer",
            "required": false,
            "default": 42,
            "label": "Seed",
            "description": "Fixed seed for a repeatable result."
        },
        {
            "tagKey": "FORMAT",
            "type": "enum",
            "enumValues": ["mp4", "webm"],
            "default": "mp4",
            "label": "Output format"
        }
    ],
    "configBody": "{\"prompt\": \"{{PROMPT}}\", \"seed\": {{SEED}}, \"format\": \"{{FORMAT}}\", \"runId\": \"{{executionId}}\"}"
}
```

:::warning[Quoting a typed tag in a `json` body is rejected]
A placeholder for a tag typed `integer`, `number`, `boolean`, or `string-list` renders a JSON **value**
and takes no quotes. A `string` or `enum` tag renders text and belongs inside the quotes of the string it
fills. Quoting a typed tag would deliver `"42"` where the pipeline expects `42`, so the template is
refused when it is saved. This check applies to `json` bodies only — `yaml`, `xml`, `openjd`, and `raw`
bodies are stored verbatim and are not shape-checked, though their tags still substitute.
:::

### One pipeline per model, one template per mode

Prefer several templates on one pipeline over several near-identical pipelines. A template may also
narrow its pipeline's own input rules through `overrides`, which accepts exactly four keys:
`inputFileArity`, `assetScope`, `metadataInputs`, and `inputFileFilters`. Any other key is rejected when
the template is saved rather than ignored at execute time, and the block is bounded at 64 KB serialized —
the same budget as the pipeline's own `systemConfig`, whose keys it replaces a subset of.

That is what lets one pipeline offer a text-to-video mode needing no input file alongside a
video-to-video mode that requires one: set the pipeline's own `inputFileArity` to the lowest any template
needs, and let each template raise it. The execute form then asks for a file only when the selected
template consumes one.

Set `inputInstructions` on a template when an operator needs guidance the field descriptions cannot
carry; it is shown on the execute form.

### Overriding a body for one run

A run may replace the stored body entirely with a `customTemplateOverride`, but only when the pipeline
sets `allowCustomTemplateOverride` or the chosen template sets `allowCustomEdit`. A `json`-format
override is held to the same shape rules as a stored body, and an unparseable one is refused at launch —
every pipeline-side configuration reader treats an unreadable configuration as _absent_ and falls back
to its defaults, so accepting one would produce a run that reports success while silently discarding
every parameter the caller set.

For the authoring and per-run bounds on templates, tag schemas, and tag values, see
[Service Quotas and Limits](../additional/quotas.md#pipeline-template-and-tag-schema-limits).

## Testing pipelines locally

### Container testing

Most pipeline containers support a `localTest` mode for development:

```bash
# Build the container
docker build -f Dockerfile -t my-pipeline:v1 .

# Run with local test input
docker run -it \
  -v ${PWD}/inputTest:/data/input:ro \
  -v ${PWD}/outputTest:/data/output:rw \
  my-pipeline:v1 "localTest" "YOUR_STAGE"
```

### Lambda testing

Test Lambda handlers locally with a mock event payload that carries the same body fields the state
machine sends — the identity fields plus the two S3 locations, and nothing else. The two locations
arrive as fully resolved `s3://` URIs, so a pipeline never has a prefix to join: the sample below shows
them for a default asset bucket registered at its root, and a bucket registered under a
`baseAssetsPrefix` yields `s3://bucket/<that prefix>/pipelines/…` in the same field.

```python
event = {
    "body": json.dumps({
        "workflowDatabaseId": "my-database",
        "workflowId": "my-workflow",
        "workflowExecutionId": "3f7c1e9a2b4d48c6a1f05e8d7c9b0a12",
        "workflowExecutionS3InputOutputBucket": "bucket",
        "executingUserName": "test-user",
        "executingRequestContext": "test-user",
        "inputManifestS3Location": "s3://bucket/pipelines/workflowExecutionInputs/3f7c1e9a2b4d48c6a1f05e8d7c9b0a12/pipeline1/manifest.json",
        "inputConfigurationS3Location": "s3://bucket/pipelines/workflowExecutionInputs/3f7c1e9a2b4d48c6a1f05e8d7c9b0a12/pipeline1/config.json",
        "TaskToken": "test-token",
    })
}
```

Input files, output paths, and asset identity are resolved from the **manifest**, so a local test also
needs a manifest object at `inputManifestS3Location` (or a stubbed
`manifestHelper.resolve_pipeline_inputs`). A mock event that hands the handler `inputS3AssetFilePath` or
the output paths directly tests a contract the deployed state machine does not send, and a handler that
passes such a test still fails on its first real invocation.

:::warning[A run with no input files takes its identity from the manifest's `outputTarget`]
For a pipeline whose `inputFileArity` is `none`, the manifest carries no input file to derive
`assetId`/`databaseId` from, and the task body does not carry them either — they come from the
manifest's `outputTarget` block. Cover that case in a local test, or the handler passes every
input-file test and then delivers an empty `assetId` to the container on exactly the runs that have no
input file.
:::

## Development checklist

Use this checklist when building a new pipeline:

-   [ ] Pipeline handler code created under `backendPipelines/`
-   [ ] `vamsExecute` Lambda passes through all Amazon S3 output paths (never hardcodes empty strings)
-   [ ] `constructPipeline` Lambda uses the correct output path for the pipeline's output type
-   [ ] Container preserves relative paths when writing asset-adjacent files
-   [ ] `assetId` resolved from the manifest in `vamsExecute` and threaded from there (vamsExecute -> constructPipeline -> container), never read off the task body or derived from S3 path segments
-   [ ] Every sub-process and log location registered (nested state machines, log groups, and any compute job the pipeline submits itself) — see [Registering sub-processes and logs](#registering-sub-processes-and-logs)
-   [ ] `SendTaskFailure` sent on every error path, not only the expected ones — including the pre-invoke rejections that fail before the container or job starts, and every post-token early `return` that emits a `4xx`
-   [ ] Every nested `RequestResponse` invoke checked for `FunctionError`, not only `StatusCode` — a nested function that raised returns 200 with `FunctionError` set, which a status-only check reads as a successful launch
-   [ ] `states:SendTaskFailure` granted on the **entry-point** Lambda builder specifically, not merely present somewhere in the builder file — see [Every failure route reports the token](#every-failure-route-reports-the-token)
-   [ ] CDK nested stack created with Lambda builders, AWS Step Functions, and compute resources
-   [ ] Every state machine takes `logs: stateMachineLogs(logGroup)` (`infra/lib/helper/stateMachineLogging.ts`): level ALL, execution data off, so the workflow task token in the state input never reaches CloudWatch Logs
-   [ ] All Lambda builders follow the standard security pattern (4 required security calls)
-   [ ] Configuration flag added to `ConfigPublic` with backward-compatibility defaults in `getConfig()`
-   [ ] Validation added in `getConfig()` for any required sub-options
-   [ ] Pipeline registered in `pipelineBuilder-nestedStack.ts`
-   [ ] VPC endpoint conditions updated if pipeline uses AWS Batch, Amazon ECS, or Amazon ECR
-   [ ] CDK Nag suppressions added with detailed justification
-   [ ] Configuration documented in the [Configuration Reference](../deployment/configuration-reference.md)
-   [ ] If the pipeline contributes embeddings, it publishes `vector.embedding.ready` with the documented `Detail` fields and holds `events:PutEvents` on the orchestration bus — see [Publishing embeddings for vector search](#publishing-embeddings-for-vector-search)

## Related pages

-   [Pipeline overview](overview.md)
-   [Deployment configuration](../deployment/configuration-reference.md)
