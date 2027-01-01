# Add VAMS Processing Pipeline

Scaffold a new VAMS processing pipeline with all required files following established patterns. This creates the complete pipeline structure including Lambda functions, container code, CDK infrastructure, Step Functions integration, VPC builder updates, config, and documentation.

## Instructions

You are scaffolding a new VAMS processing pipeline. Follow `backendPipelines/CLAUDE.md` "Adding a New Processing Pipeline" and `infra/lib/nestedStacks/pipelines/CLAUDE.md` "Pipeline Nested Stack Pattern" — the authoritative checklists. Neither auto-loads from the repo root, so read both before scaffolding; the root `CLAUDE.md` "Adding a New Processing Pipeline" section is a summary that points at them. VAMS pipelines process assets through AWS Step Functions state machines with Lambda orchestration and either Lambda containers or Batch/Fargate for heavy processing.

### Step 1: Gather Requirements

**User-launched runs are jobs.** A pipeline a user starts through its own API tracks its run as a job kind of the core Jobs framework (`backend/CLAUDE.md`, "Jobs") or on the core workflow engine; it does not add a job table, status route or cancel route.

**Which lane.** Pipelines are not add-ons: an upstream pipeline uses the core steps below. A system pipeline that only an add-on launches is built in that add-on's stack. A pipeline that integrates an external solution, such as a vendor's processing service, is still added as a pipeline, gated by its own `app.pipelines.*` switch; the add-on lane (root `CLAUDE.md` "Core, add-on and custom", `documentation/docusaurus-site/docs/developer/addons-overview.md`) is for the functionality that rule classifies as an add-on, built under `infra/lib/nestedStacks/addon/`, and the add-on viewers. A fork follows fork mode.

**Fork mode.** Steps 5–8 below edit core files (`pipelineBuilder-nestedStack.ts`, `vpcBuilder-nestedStack.ts`, `config.ts` and the config templates), which conflict on every upstream merge. When the pipeline is being added in a **fork** of VAMS rather than contributed upstream, prefer an approach that edits none of them: deploy the pipeline as its own stack and register it through the API (`documentation/docusaurus-site/docs/pipelines/custom-pipelines.md`), or as an externally owned pipeline bridge (`app.pipelines.externalPipelineBridges` in `deployment/configuration-reference.md`), which resolves the orchestration bus, workflow role and `vamsSchema` import function from SSM at its own deploy time. The custom nested stack (`infra/lib/nestedStacks/custom/customResources.ts`) is not a pipeline seam: it does not depend on the stack that builds the `vamsSchema` import function, and a Batch/ECS/Fargate pipeline also needs the core VPC builder condition blocks (Step 7). See `documentation/docusaurus-site/docs/developer/customizing-vams.md`. The backend layout, `assetId` threading and output-path rules apply unchanged.

Ask the user for:

-   **Pipeline name**: A descriptive name in camelCase (e.g., `meshOptimizer`, `imageClassifier`, `pointCloudProcessor`)
-   **Pipeline category**: One of `conversion`, `preview`, `genAi`, `multi`, `3dRecon`, `simulation` (determines folder location)
-   **Input file types**: Which file extensions the pipeline processes (e.g., `.obj, .fbx, .stl`)
-   **Processing type**: `lambdaContainer` (for short tasks < 15min) or `batchFargate`/`batchGpu` (for long-running tasks or GPU). An agentic pipeline may additionally offer Amazon Bedrock AgentCore Runtime behind a per-deployment `runtime` switch — the GenAI CAD STEP agent (`infra/lib/nestedStacks/pipelines/genAi/cadStepAgent/`) is the precedent: one container image serves both runtimes, CodeBuild builds `linux/arm64` for AgentCore and `linux/amd64` for Fargate, the AgentCore branch is commercial-partition-only and requires `useCodeBuild`, and the VPC builder blocks are gated on the Fargate runtime alone.
-   **Description**: What the pipeline does
-   **GPU required**: Whether the container needs GPU access (affects `batch-gpu-pipeline` vs `batch-fargate-pipeline` construct)
-   **Output type**: File-level outputs (new files, `.previewFile.X` thumbnails), asset-level preview, metadata, or auxiliary/viewer data — this determines which output S3 path the pipeline writes to
-   **Per-run execution options**: which settings an operator should be able to choose at launch — a prompt, a seed, a quality preset, a target format, a mode. Each becomes a typed tag in a template's `tagSchema`, referenced as `{{tagName}}` in its config body (see Step 4, "Templates"). Ask specifically: does the pipeline generate **more than one output format or mode**? If so it wants several templates over one pipeline, not several pipelines.

### Step 2: Understand the Pipeline Architecture

Every VAMS pipeline follows this Step Functions flow:

```
vamsExecute (Lambda) -> openPipeline (Lambda) -> constructPipeline (Lambda) -> [Container Task] -> pipelineEnd (Lambda)
```

-   **vamsExecute**: The VAMS-facing Lambda invoked by the workflow execution system. Resolves the `assetId` and all output paths from the workflow manifest and starts the pipeline.
-   **openPipeline**: Starts the pipeline Step Functions state machine with input parameters and S3 paths.
-   **constructPipeline**: Prepares the container task definition (S3 paths, merged parameters).
-   **Container Task**: The actual processing — Lambda container or Batch/Fargate task in `backendPipelines/{category}/{pipelineName}/container/`.
-   **pipelineEnd**: Cleanup + Step Functions task token callback.

All four Lambdas live in `backendPipelines/{category}/{pipelineName}/lambda/`.

**Do not hook the pipeline into the workflow core.** A feature that runs a workflow tracks it by storing the `workflowExecutionId` on its own record and reading the run status from the existing execution tracking (execution rows, read-time reconcile, the status-change rule) when its own record is read; it does not register a callback with the workflow core. Core workflow code never names or calls a specific pipeline. Clean up a feature's leftover artefacts with S3 lifecycle rules (e.g. abort incomplete multipart uploads) rather than a terminal hook. Never add the pipeline's name to `backend/backend/common/workflows/`, `backend/backend/handlers/workflows/` or `infra/lib/lambdaBuilder/workflowFunctions.ts` (`backendPipelines/CLAUDE.md` "Adding a New Processing Pipeline").

#### Pipeline S3 Output Paths (critical)

Each pipeline step reads these paths from its manifest (`manifestHelper.resolve_pipeline_inputs`), not from the Step Functions body. Use the correct one (see `backendPipelines/CLAUDE.md` "Pipeline S3 Output Paths" for the full rules, including the `constructPipeline` auxiliary-path fallback and the relative-path derivation):

| Path                                   | Bucket    | Use For                                                                                                                                                                                                                                    |
| -------------------------------------- | --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `outputS3AssetFilesPath`               | Asset     | File-level outputs: new files, file previews (`.previewFile.X`). Versioned.                                                                                                                                                                |
| `outputS3AssetPreviewPath`             | Asset     | Asset-level previews only (whole-asset representative image). Versioned.                                                                                                                                                                   |
| `outputS3AssetMetadataPath`            | Asset     | Metadata / attribute JSON. Versioned. Naming decides the target — see below.                                                                                                                                                               |
| `outputS3AssetResultsPath`             | Asset     | Result files recorded as the execution's output results (not on the asset); `execution.status.json` is reserved for a pipeline-reported outcome and `execution.outputs.json` for the list of direct writes (`backendPipelines/CLAUDE.md`). |
| `inputOutputS3AssetAuxiliaryFilesPath` | Auxiliary | Temporary working files or special non-versioned viewer data only.                                                                                                                                                                         |

**Metadata / attribute output naming.** The process-output step decides what a JSON file under
`outputS3AssetMetadataPath` means from its **file name**, matched on suffix anywhere under the path:

| File the pipeline writes            | Applied to                       | Store           |
| ----------------------------------- | -------------------------------- | --------------- |
| `asset.metadata.json`               | The asset (recorded against `/`) | Asset metadata  |
| `<relativeFilePath>.metadata.json`  | That file                        | File metadata   |
| `<relativeFilePath>.attribute.json` | That file                        | File attributes |

`asset.metadata.json` is a reserved basename — any other `*.metadata.json` is treated as file-level,
so an asset-level file under a different name writes file metadata against a nonexistent path. Body
for all three (`type` is auto-corrected from the file name; `updateType` is `update` or `replace_all`):

```json
{
    "type": "metadata",
    "updateType": "update",
    "metadata": [{ "metadataKey": "K", "metadataValue": "V" }]
}
```

**A pipeline may write a new file AND metadata for that new file in the same run.** Files under
`outputS3AssetFilesPath` are ingested before the metadata path is listed, so the file exists on the
asset by the time its metadata is written. Name the metadata file after the file's final
asset-relative path (including the workflow's `defaultOutputFileBaseExecutionPathExtension`), not its
absolute S3 key.

**Rules:**

1. The `vamsExecute` lambda **must pass through all output paths** resolved from its manifest — never hardcode empty strings. The workflow's process-output step depends on finding files at these locations.
2. The `constructPipeline` lambda uses the appropriate output path for the container's output target, falling back to the auxiliary path only for direct/local invocations where workflow context is unavailable.
3. **Containers must preserve the input file's relative path** when writing asset-adjacent outputs. An asset file's key is the asset's root key followed by its relative path; the root is usually `{baseAssetsPrefix}{assetId}/`, but an asset created on an existing bucket folder (`bucketExistingKey`) keeps that folder as its root, so its keys need not contain the asset ID. Outputs must keep the input's relative subdirectory so process-output can locate them: take it from the folder of the first manifest input entry's `relativePath`, never from the key.
4. **Thread where the input sits in its asset, and `assetId`, from the manifest — never derive either from S3 path segments.** vamsExecute copies the first input entry's `relativePath`, `assetRootS3Key` and `assetRootBucket` (`resolved['inputFiles'][0]`) as `inputRelativePath`, `inputAssetRootS3Key` and `inputAssetRootBucket`, and `resolved['assetId']` → openPipeline names each on the state machine input → constructPipeline puts them on the definition (a strict-dataclass image: `"inputAsset"` in the second Batch command element) → the container takes the subfolder from `relativePath`. Join `assetRootS3Key` only with `assetRootBucket`: a chained input is read from the run bucket while its asset root stays in the asset bucket. Search the key for the asset ID only for a launch without `relativePath`, guarded for a key without it. Add the pipeline to `MANIFEST_PATH_PIPELINES` in `backendPipelines/tests/test_pipeline_input_asset_location.py` (its handler files, an input `extension` its gate admits, and any `config`, `event` or `env` its handlers require; the test calls each hop with stub events) and its own suite to `PER_PIPELINE_SUITES`:

```python
# relative_path is the definition's inputRelativePath ("" when the launch named none)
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

5. **Read the input at its launch version.** vamsExecute forwards `resolved['inputVersionId']` → openPipeline puts `"inputVersionId"` on the state machine input → constructPipeline puts it on the definition (only when non-empty, so an image built before the field still parses a no-version definition) → the container passes it as `VersionId` on every read of the input file (download, HEAD/size checks, streamed GETs; `aws s3api get-object --version-id` for an AWS CLI container), and sends exactly today's call when it is `""`. A version deleted after launch fails the run naming the file and version. Grant the container role `s3:GetObjectVersion` on the asset buckets. `backendPipelines/tests/test_pipeline_input_versions.py` and `infra/test/pipelines/pipelineInputVersionGrants.test.ts` fail on a pipeline that misses either; see `backendPipelines/CLAUDE.md` "Input Version Threading".

6. **A pipeline that writes into an asset directly** stamps each object with `build_workflow_provenance_metadata(…)` (`backend/backend/common/workflows/workflowProvenance.py`) using the asset row's `databaseId` and `assetId` (six keys: `databaseid`, `assetid`, `vams-changesource: "workflowExecution"`, `vams-changeuserid`, `vams-changeworkflowid` and `vams-changeworkflowexecutionid`), sets `ACL: bucket-owner-full-control`, and vendors a byte-identical copy of `workflowProvenance.py` with an md5-parity test, and lists each write in `execution.outputs.json` under `outputS3AssetResultsPath`; see `backendPipelines/CLAUDE.md` "Direct Stamped Writes" and "Listing Direct Writes".

### Step 3: Create Backend Pipeline Files

Create the following directory structure. **Every pipeline `lambda/` directory MUST include `__init__.py` and `customLogging/` package files** — without them, Lambda fails at import time with `No module named 'customLogging'`:

```
backendPipelines/
  {category}/
    {pipelineName}/
      lambda/
        __init__.py                       # Package marker (copy from existing pipeline)
        customLogging/
          __init__.py                     # Package marker
          logger.py                       # safeLogger (copy from e.g. backendPipelines/3dRecon/splatToolbox/lambda/customLogging/logger.py)
        vamsExecute{PipelineName}.py      # VAMS-facing entry (threads assetId + output paths)
        openPipeline.py                   # Step Functions starter
        constructPipeline.py              # Container/Batch job definition builder
        pipelineEnd.py                    # Cleanup + task token callback
      container/
        Dockerfile
        pyproject.toml                    # uv project: the container's direct Python dependencies
        uv.lock                           # `uv lock`; audited in CI with no workflow edit
        requirements.txt                  # `uv export` of uv.lock; the Dockerfile pip-installs this file
        ...                               # Processing code + utils (copy utils/ from an existing pipeline)
```

**Python dependencies use uv.** Every directory the build pip-installs from (the container, a pipeline Lambda layer, a Lambda whose code ships its own requirements) gets a `pyproject.toml` (`requires-python` at the image or runtime Python, `[tool.uv]` with `package = false`, the repository's `required-version`, `exclude-newer = "7 days"`, `environments = ["sys_platform == 'linux'"]`), a `uv.lock`, and the committed hashed export (`requirements.txt`, or `requirements.lock` where the Dockerfile installs that name), following `backend/CLAUDE.md` "Updating Python Dependencies (uv-Managed)". The `python-dependency-audit` CI job must stay green. `infra/test/ci/pythonDependencyLocks.test.ts` fails a new requirements file or pyproject without a `uv.lock`; a reasoned entry in `.github/python-lock-exemptions.json` is the only alternative, and reviewers decide it.

**Copy the lambda files from a recent, similar pipeline** (e.g., `backendPipelines/conversion/coordinateTransform/` for Batch Fargate, `backendPipelines/3dRecon/splatToolbox/` for Batch GPU) and adapt them, rather than writing from scratch. When adapting, verify:

-   `vamsExecute` resolves its inputs **from the manifest, not from the event body**. The Step Functions body carries only the workflow-execution identity, the I/O bucket, the executing-user context, `inputManifestS3Location`, `inputConfigurationS3Location`, and `TaskToken` (callback only). Input files, output paths, and asset identity come from `manifestHelper.resolve_pipeline_inputs(data, s3_client)`. Indexing the body for `inputS3AssetFilePath` or the output paths raises `KeyError` on the first invocation.
-   `vamsExecute` then forwards ALL resolved output paths (`outputS3AssetFilesPath`, `outputS3AssetPreviewPath`, `outputS3AssetMetadataPath`, `inputOutputS3AssetAuxiliaryFilesPath`) plus `assetId` / `databaseId` to `constructPipeline` — no hardcoded empty strings.
-   `constructPipeline` reads those forwarded keys from its own event, includes `assetId` in the pipeline definition dict, and selects the correct output path for the container's output target.
-   The container reads `assetId` from the PipelineDefinition and preserves relative subdirectories in output S3 keys.
-   Standard container utilities (S3 download/upload, Step Functions task token helpers, logging) are copied from a reference pipeline's container support package. **Do not name that package `utils`** if the container also vendors upstream third-party source — a top-level `utils` collides with an upstream `utils.py` on the same import name and one side's imports break. Use a distinct name (the Splat Toolbox container uses `vams_utils`).
-   `manifestHelper.py` is vendored per pipeline and must be byte-identical across pipelines; copy it, do not re-implement it.
-   The container Dockerfile drops to a non-root `USER` and runs `RUN chmod -R a+rX <path>` **on the line immediately after every `COPY` of source it reads** (copy the pattern from `backendPipelines/preview/3dThumbnail/container/Dockerfile`). `docker COPY` preserves the build host's umask and copies files root-owned, so a hardened build host (umask `077` STIG default on RHEL/Amazon Linux, or `027` in locked-down CI) produces root-owned `600`/`640` files the non-root user cannot read — Python raises `PermissionError: [Errno 13]` at import (not `ModuleNotFoundError`; the directory is recreated `0755`). The image builds green and fails only at container runtime. `a+rX` adds no execute bit to plain files; `COPY --chown=<user>` is NOT sufficient (owner-only read, mode stays restrictive). The Batch job definition sets no user override, so the image's `USER` is what runs. Reference: `backendPipelines/CLAUDE.md` "A Non-Root Container Normalizes Read Bits on the Source It COPYs".
-   The container Dockerfile **pins every dependency** so two builds of one commit ship the same code: Python packages from the hashed `uv export` of the container's `uv.lock` (`requirements.txt`, or `requirements.lock` where the Dockerfile installs that name) installed with `pip install --require-hashes --only-binary :all:`, npm tools from a committed `package-lock.json` with `npm ci`, a downloaded release tarball at a fixed version with its SHA-256 checked in the same `RUN`, and build tools in a builder stage with the runtime stage on the same digest-pinned base image. Each stage's package-install `RUN` runs `apt-get update && apt-get upgrade -y` before `apt-get install -y --no-install-recommends`. Copy the pattern from `backendPipelines/preview/3dThumbnail/container/Dockerfile`. Reference: `backendPipelines/CLAUDE.md` "Pinning a Container's Dependencies".
-   A container that decodes images or video from an asset treats them as untrusted input: it checks the pixel count from the header against a memory-derived budget before allocating a raster, refuses a TIFF compression outside its allowlist before any decoder runs, opens video as a local file through a format allowlist with `protocol_whitelist` `file`, and generates its test fixtures in code. Reference: `backendPipelines/CLAUDE.md` "Decoding Untrusted Images and Video".
-   `openPipeline` (or the lambda that submits a Batch job itself) **registers its sub-process and log sources** with one `pipeline.execution.register` event on the orchestration bus — `Source` = the payload's `orchestrationEventPrefix` (already ends in `.pipeline.<pipelineExecutionId>`), `EventBusName` = `ORCHESTRATION_BUS_NAME`, `Detail` = `{pipelineExecutionId, subExecution, logs}`. `subExecution` is `{resourceType: "stepFunctionsExecution", stateMachineArn, executionArn, label}` or, for a job the lambda submits itself, `{resourceType: "batchJob", jobId, stageName, label}` so abort terminates it and its container stream resolves through `batch:DescribeJobs`. `logs[]` is the state-machine log group (`sourceType: "stateMachine"`, `label`) plus one container entry per Batch state (only the state the run is routed to when several states share one job definition), emitted only when the env vars are set: `{logGroupArn: BATCH_JOB_LOG_GROUP_ARN, logGroupName: BATCH_JOB_LOG_GROUP_NAME, logStreamName: "", logStreamPrefix: f"{BATCH_JOB_DEFINITION_NAME}/default/", stageName: <Batch state name>, sourceType: "batch", label: f"{state} container"}`. `stageName` must equal the ASL state name — the CDK construct id of the Batch task — and be declared as a module-level `*_STATE_NAME = "..."` literal (the infra tests read it); a copied `BATCH_STATE_NAME` still names the reference pipeline's construct, so rename it together with the construct. An entry carrying only the four location keys (`logGroupArn`, `logGroupName`, `logStreamName`, `logStreamPrefix`) stays valid. Copy `batch_container_log_entry` / `register_sub_execution` from `backendPipelines/preview/3dThumbnail/lambda/openPipeline.py` and keep `put_events` best-effort. Reference: `backendPipelines/CLAUDE.md` "Registering Sub-Processes and Logs".
-   **Every job the pipeline starts carries the pipeline job tags** (`vams:stackname`, `vams:pipeline`). Add the pipeline's value to `VAMS_PIPELINE_TAG_VALUES` in `infra/lib/nestedStacks/pipelines/constructs/pipelineJobTags.ts`. A Step Functions Batch state is a `TaggedBatchSubmitJob` or `StateTimeoutBatchSubmitJob` with `jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.<pipeline>)`, never a plain `tasks.BatchSubmitJob`. A lambda that submits a Batch job itself gets `configureLambdaBatchJobTagging(fn, tags)` in the construct and sets `submit_params["tags"]` from `PIPELINE_JOB_TAGS`. An ECS RunTask state tags its task definition with `tagEcsTaskDefinition` and propagates from it. `infra/test/pipelines/pipelineJobTags.test.ts` fails on a site without them. Reference: `infra/lib/nestedStacks/pipelines/CLAUDE.md` "Every Job a Pipeline Starts Carries the Pipeline Job Tags".

Full field-by-field reference: [The pipeline input contract](../../documentation/docusaurus-site/docs/pipelines/custom-pipelines.md#the-pipeline-input-contract).

### Step 4: Author the vamsSchema Registration Bundle

**Without this the pipeline's AWS resources deploy but nothing appears in VAMS.** Registration is what
creates the pipeline, its templates, and a runnable workflow in the V2 tables. Create:

```
backendPipelines/{category}/{pipelineName}/vamsSchema/
    pipeline.json                  # required
    workflow.json                  # optional — one built-in workflow for the pipeline
    templates/{templateId}.json    # optional — one file per configuration template
```

`pipeline.json` carries **no ARNs or account ids** — the execution target is injected at deploy time
from `resourceOverrides` per `executionConfig.executionType`. Author the block for the type with its
resource fields empty (`"lambda": {}`, `"sqs": {}`, …). Copy the shape from
`backendPipelines/conversion/3dBasic/vamsSchema/pipeline.json`.

Set `"isSystem": true` (a JSON boolean) in `pipeline.json` and `workflow.json` only for a deployment-owned
pipeline that VAMS itself launches: the API then refuses every change except the `enabled` switches and
template content, and its runs are hidden from the execution lists by default. The shipped example is
`backendPipelines/utility/zipArchive/vamsSchema/` (rules: `backendPipelines/CLAUDE.md` "System Pipelines").

Verify these seven things, each of which silently produces an unusable pipeline when wrong:

1.  **`systemConfig.inputFileFilters.allow` matches the file types the container actually handles.**
    These globs are what the execute API and the file-upload trigger match against; a missing
    extension makes the pipeline unselectable for that type with no error.
2.  **A `requireTemplate: true` pipeline has a default template.** Execute auto-selects the default; with
    none, every caller must name a `templateId`. A bundle with exactly one template has it promoted
    automatically — with two or more, mark one `"isDefault": true`.
3.  **`inputFileArity: "none"`** means there are no input files, so `assetId` / `databaseId` resolve from
    the execution's output target (`outputAssetId` / `outputDatabaseId`), not from an input file.
4.  **`assetScope` accepts two vocabularies** — the shorthand `{"wholeAsset": true|false}` and the
    canonical four `*Allowed` keys. A malformed value can fail the import while the deploy still exits
    0, so always confirm the row landed.
5.  **Declare only the `systemConfig` fields that differ from the defaults.** The stored record
    replaces `systemConfig` wholesale rather than merging, so registration fills every field a bundle
    omits with its documented default before writing — including inside nested maps, so naming one
    `assetScope` rule does not drop its siblings. A partial block is therefore safe, and a future
    `systemConfig` field cannot change what an existing bundle means.
    **An `inputFileArity: "none"` workflow needs an explicit `outputTarget`:** with no input file there
    is no asset to lock output to, so it must be either results-only (`locationType: "none"`) or
    `{"locationType": "asset", "allowOverride": true}` so a destination can be chosen per run.
    Registration runs the same model validation as the API and FAILS the deploy on a bundle that
    cannot execute, rather than storing an unusable row.
6.  **Let the TEMPLATE decide whether a step needs an input file.** For a pipeline with several modes,
    set its `inputFileArity` to the LOWEST any template needs (usually `none`) and let each template
    raise it through `overrides` (`inputFileArity`, `assetScope`, `metadataInputs`,
    `inputFileFilters`). One pipeline per MODEL, not per mode — and the execute form asks for a file
    only when the chosen template consumes one. A workflow's arity is authored, so set it to the
    MAXIMUM any pipeline/template combination in that workflow can require.
7.  **A container must not create its own per-job output folder.** The workflow's
    `defaultOutputFileBaseExecutionPathExtension` (e.g. `/{{jobName}}/`) is what separates runs, and it
    is inserted just above each output file's own name so the container's folders are preserved. A
    container-side job folder shows up as a stray level inside every asset. Set
    `allowWorkflowTriggerChaining: true` only if this workflow should run on ANOTHER workflow's output
    (a preview or metadata built-in acting on a conversion's result); a workflow never fires on its own
    output regardless.

#### Templates: turning a pipeline into a form operators fill in

A template is the mechanism that gives a pipeline **per-run, operator-facing execution options** —
a generation prompt, a seed, an output format, a quality preset — without a code change and without a
separate pipeline per variation. It has two halves:

-   **`configBody`** — the configuration document delivered to the container, containing
    `{{tagName}}` placeholders.
-   **`tagSchema`** — the typed declaration of those placeholders. It is what the execute form renders
    as fields, and what the API validates a run's supplied values against.

At launch, VAMS substitutes the values into the body and writes the result to the run's
`config.json`; the container reads it via `manifestHelper.fetch_input_configuration()`. Nothing in the
container needs to know a template exists.

Two kinds of placeholder resolve in a config body, and the distinction decides who supplies the value:

| Placeholder                                    | Who supplies it                          | Resolved                                  |
| ---------------------------------------------- | ---------------------------------------- | ----------------------------------------- |
| **User tags** — the template's own `tagSchema` | The operator, per run (or the `default`) | At launch, from the execute request       |
| **System tags** — the fixed catalog            | VAMS, automatically                      | Per pipeline task, from execution context |

System tags are never declared in a `tagSchema` and never supplied by a caller — they are always
available. They cover execution/workflow identity, timestamps, the first input file's location and
name parts, input-file collections, every output prefix, auxiliary paths, and the metadata/config S3
locations. The catalog is `backend/backend/common/workflows/templateTags.py`, mirrored for authors in
`web/src/features/orchestration/components/SystemTagHelp.tsx`; a `tagKey` that collides with a reserved
system tag name is rejected at save.

**A `tagSchema` field** (`TemplateTagFieldModel`, `backend/backend/models/pipelines.py`):

| Field         | Required | Notes                                                                                     |
| ------------- | -------- | ----------------------------------------------------------------------------------------- |
| `tagKey`      | yes      | `[A-Za-z0-9_]+` only, so `{{tagKey}}` is substitutable. Max 128 chars.                    |
| `type`        | no       | One of `string`, `integer`, `number`, `boolean`, `string-list`, `enum`. Default `string`. |
| `required`    | no       | Default `false`. A required tag with no value fails the launch.                           |
| `default`     | no       | Used when the operator supplies nothing. Must itself be valid for `type`.                 |
| `enumValues`  | for enum | Non-empty list; `enum` without it is rejected at save.                                    |
| `label`       | no       | Field label in the execute form.                                                          |
| `description` | no       | Helper text in the execute form — where you explain units, ranges, and fallbacks.         |

**Quoting in a `json` config body is validated at save, and it is the one thing authors get wrong.**
A placeholder for a tag typed `integer`, `number`, `boolean`, or `string-list` renders a JSON _value_
and therefore takes **no quotes**; a `string` or `enum` tag renders text and must sit **inside** the
quotes of the string it fills:

```json
{ "steps": {{STEPS}}, "scale": {{SCALE}}, "debug": {{DEBUG}}, "prompt": "{{PROMPT}}" }
```

Quoting a typed tag would deliver `"150"` where the pipeline expects `150`, so the save is rejected
rather than the mistake surfacing as a malformed config at run time. The same rule applies to the two
"JSON value" system-tag groups (e.g. `"files": {{assetFileKeyArray}}`). This gate is **json-only** —
`yaml`, `xml`, `openjd`, and `raw` bodies are stored verbatim and are not shape-checked, and their tag
substitution is unaffected.

**One pipeline per MODEL, one template per MODE.** Prefer several templates over several
near-identical pipelines. A template may also narrow its pipeline's own settings through `overrides`,
limited to exactly four keys (`TEMPLATE_OVERRIDABLE_KEYS`): `inputFileArity`, `assetScope`,
`metadataInputs`, `inputFileFilters`. Any other key is rejected at save rather than ignored at execute
time. That is what lets one pipeline carry a text-to-video mode needing no input file and a
video-to-video mode needing one — see rule 6 above.

Give a template `inputInstructions` (max 4096 chars) when an operator needs guidance the field
descriptions cannot carry; it is displayed on the execute form.

A run may bypass the stored body entirely with a `customTemplateOverride`, but only when the pipeline
sets `allowCustomTemplateOverride` or the chosen template sets `allowCustomEdit`. A `json`-format
override is held to the same shape rules as a stored body — an unparseable one is refused at launch,
because every pipeline-side config reader treats an unreadable configuration as _absent_ and falls back
to its defaults, which would otherwise mean a SUCCESSFUL run with the caller's parameters silently
dropped.

Authoring limits (all reject at save; see `documentation/docusaurus-site/docs/additional/quotas.md`):
250 tag definitions per schema, 128-char `tagKey`, 1024-char `label`/`description`, 250 `enumValues` of
256 chars, 4096-char serialized `default`.

Register the bundle from the pipeline's nested stack with the `VamsSchemaRegistration` construct,
passing the deploy-time resolved resource values:

```typescript
new VamsSchemaRegistration(this, "MyPipelineSchema", {
    importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
    artefactsBucket: props.storageResources.s3.artefactsBucket,
    vamsSchemaDir: path.join(
        __dirname,
        "../../../../../backendPipelines/{category}/{pipelineName}/vamsSchema"
    ),
    resourceOverrides: { lambdaName: myPipelineFunction.functionName },
    idOverrides: { pipelineId: "{pipeline-id}", workflowId: "{pipeline-id}" },
    triggerEnabled:
        props.config.app.pipelines.useMyPipeline.autoRegisterAutoTriggerOnFileUpload === true,
});
```

Registration is idempotent: a redeploy overwrites the definition and clears the archived flag, so it
never duplicates a pipeline or leaves one hidden.

A pipeline shipped **with the deployment** may set `"isSystem": true` in `pipeline.json` and `workflow.json` and a category of the form `SYSTEM - <Area>`. The importer is the only writer of that flag — the API ignores it — and a system record is read-only through the API except for `enabled`, template `configBody`/`tagSchema`/`webFormJson`, and trigger `enabled`; each deployment re-asserts the shipped values. Use it only for pipelines VAMS owns; a customer-authored pipeline is never a system pipeline. Document a system pipeline in `documentation/docusaurus-site/docs/pipelines/system-pipelines.md` as well as on its own page.

### Step 5: Create CDK Infrastructure

Follow the pipeline nested stack pattern:

```
infra/lib/nestedStacks/pipelines/{category}/{pipelineName}/
    {pipelineName}Builder-nestedStack.ts    # Stack definition
    constructs/
        {pipelineName}-construct.ts         # Infrastructure construct
    lambdaBuilder/
        {pipelineName}Functions.ts          # Lambda builder functions
```

#### Pipeline Construct

Create `constructs/{pipelineName}-construct.ts` following an existing construct (e.g., `conversion/coordinateTransform/constructs/coordinateTransform-construct.ts` or `3dRecon/splatToolbox/`). The construct should:

1. Create the constructPipeline, openPipeline, and pipelineEnd Lambdas
2. Create the container task (Batch Fargate via `BatchFargatePipelineConstruct`, Batch GPU via `batch-gpu-pipeline`, or Lambda container)
3. Create the Step Functions state machine linking them
4. Create the vamsExecute Lambda that starts the state machine
5. Export `pipelineVamsLambdaFunctionName` for pipeline registration
6. Build container IAM policies: input bucket policy from the global asset bucket registry (`s3AssetBuckets.getS3AssetBucketRecords()`), output/auxiliary bucket policy, and Step Functions task-token policy
7. Support `autoRegisterWithVAMS` (custom resource registering the pipeline/workflow during deployment) and, if applicable, `autoRegisterAutoTriggerOnFileUpload`

#### Lambda Builder Functions

Create `lambdaBuilder/{pipelineName}Functions.ts` following existing pipeline lambda builders. Each function needs:

-   Standard signature with scope, layer, storageResources, config, vpc, subnets
-   Code path pointing to `backendPipelines/{category}/{pipelineName}/lambda`
-   The security helper calls, including `suppressCdkNagLambda(fun)` on every Lambda
-   The registering lambda's environment carries `ORCHESTRATION_BUS_NAME` (plus `orchestrationBus.grantPutEventsTo(fun)`), the nested state machine's `STATE_MACHINE_LOG_GROUP_NAME` / `STATE_MACHINE_LOG_GROUP_ARN`, the container log group env from `infra/lib/helper/batchJobLogGroup.ts` (`BATCH_JOB_LOG_GROUP_NAME` / `BATCH_JOB_LOG_GROUP_ARN`) — a **Fargate** pipeline spreads `...vendedBatchJobLogGroupEnvironment(containerLogGroup)` with the VAMS-owned `/aws/vendedlogs/Pipelines/<Name><hash>` group it passed to `BatchFargatePipelineConstruct` as `logGroup`; a **GPU** pipeline whose `CfnJobDefinition` sets no log configuration spreads `...batchJobLogGroupEnvironment()` (AWS Batch's default `/aws/batch/job`) — and `BATCH_JOB_DEFINITION_NAME` — the job definition **name**: Fargate `batchPipeline.batchJobDefinition.jobDefinitionName`; a GPU `CfnJobDefinition` with a `jobDefinitionName` prop → that prop; an unnamed `CfnJobDefinition` → `jobDefinitionNameFromRef(jobDef.ref)`. Never `.ref` (the ARN with revision) and never `formatArn(..., SLASH_RESOURCE_NAME)` for the group ARN — both fail the backend validators and leave the container source `unscoped`. Registering a group the job definition does not write to is not caught at synth; `batchLogRegistrationEnvFargate.test.ts` asserts the registered group IS the job definition's `awslogs-group`.
-   Note: pipeline Lambdas use **legacy table-name environment variables** (they are excluded from SSM resource-name resolution)

#### Pipeline Nested Stack

Create `{pipelineName}Builder-nestedStack.ts`:

```typescript
import { Construct } from "constructs";
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { NestedStack } from "aws-cdk-lib";
import { {PipelineName}Construct } from "./constructs/{pipelineName}-construct";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../../../config/config";

export interface {PipelineName}NestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowFunctionName: string;
}

export class {PipelineName}NestedStack extends NestedStack {
    public pipelineVamsLambdaFunctionName: string;
    constructor(parent: Construct, name: string, props: {PipelineName}NestedStackProps) {
        super(parent, name);

        const pipeline = new {PipelineName}Construct(this, "{PipelineName}Pipeline", {
            ...props,
        });

        this.pipelineVamsLambdaFunctionName = pipeline.pipelineVamsLambdaFunctionName;
    }
}
```

### Step 6: Register Pipeline in Pipeline Builder

Update `infra/lib/nestedStacks/pipelines/pipelineBuilder-nestedStack.ts`:

1. Add import for the new nested stack
2. Add config flag check: `if (props.config.app.pipelines.use{PipelineName}.enabled)`
3. Instantiate the nested stack with standard props
4. Add the `pipelineVamsLambdaFunctionName` to the `pipelineVamsLambdaFunctionNames` array

### Step 7: Update the VPC Builder (Batch/ECS/Fargate pipelines)

**CRITICAL:** A pipeline whose compute is an AWS Batch, ECS, or Fargate job goes into some of the condition blocks in `infra/lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts` — **which ones depends on the subnets its compute runs in**, read from what `pipelineBuilder-nestedStack.ts` passes as `pipelineSubnets`, plus a service-endpoint gate when the container calls a service that has no endpoint yet. A Lambda-only pipeline goes in **no** block. The rule and the current flag lists are in `infra/lib/nestedStacks/pipelines/CLAUDE.md` ("VPC Builder Updates") and its mirror `.kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md`. Search for `useSplatToolbox` (private, all three blocks), `usePreview3dThumbnail` (isolated, block 2 only) and `useGenAiVideoSopBom` (isolated, block 2 and its service gate) to find the locations.

| Block                                                                           | Isolated-subnet pipeline | Private-subnet pipeline |
| ------------------------------------------------------------------------------- | ------------------------ | ----------------------- |
| 1. **Subnet creation** — pushes `subnetPublicConfig`/`subnetPrivateConfig`      | No                       | Yes                     |
| 2. **Pipeline-only endpoints** — Batch, ECR API, ECR Docker (`"BatchEndpoint"`) | Yes                      | Yes                     |
| 3. **ECS endpoint** — the `needsEcsPrivate` variable                            | No                       | Yes                     |

Listing an isolated-subnet pipeline in block 1 creates one NAT gateway per Availability Zone that nothing routes through; omitting block 2 for any container pipeline fails the job at task start because the image cannot be pulled. When only an optional branch of the pipeline uses a container (a `useFargateRenderer`-style sub-flag), key the block condition **and** the `vpcRequiringFeatures` entry in `config.ts` on `enabled && <sub-flag>`, not on the pipeline's `enabled` alone.

Add the new flag to `privateSubnetBatchFlags` or `isolatedSubnetBatchFlags` in `infra/test/security/vpcEndpointsAndAuthGrants.test.ts`, which asserts each listed flag's block membership. `infra/test/pipelines/coordinateTransformVpcPlacement.test.ts` asserts both directions at synth.

### Step 8: Add Config Flag

1. Add the pipeline block to the `ConfigPublic` interface in `infra/config/config.ts` under `pipelines`. Standard fields: `enabled`, `autoRegisterWithVAMS`, and where applicable `autoRegisterAutoTriggerOnFileUpload`, `useCodeBuild`.
2. Add a backward-compatibility `undefined` check with defaults in `getConfig()`.
3. Add validation in `getConfig()` if constraints exist. If the pipeline needs a VPC, add it to the `vpcRequiringFeatures` checks.
4. Update **ALL** config template files: `config.template.commercial.json`, `config.template.govcloud.json`, AND `config.template.eusovereign.json` — a missed template silently drops operator-set values.
5. Update `config.json` for the active deployment.
6. A pipeline stack that adds an event source mapping, a Glue database or a Lambda log format follows Partition Portability items 1 and 10-12 in `infra/CLAUDE.md`, and pairs each restricted-partition assertion with a commercial control.

### Step 9: Update Documentation and Steering

1. **`documentation/docusaurus-site/docs/deployment/configuration-reference.md`**: add a section for the pipeline documenting every config option, following the existing pipeline-section format.
2. **`documentation/docusaurus-site/docs/pipelines/`**: create a new pipeline page, add it to `documentation/docusaurus-site/sidebars.ts`, add the pipeline to the `pipelines/overview.md` built-in table **and** VPC chart, and to `overview/features.md` (table row **and** the spelled-out count sentence — they must agree). A system pipeline is also listed in `pipelines/system-pipelines.md`.
3. **License notices**: when the pipeline adds a third-party library, base image, or model, add entries to **both** the repo-root `NOTICE.md` (per-pipeline dependency table) and `documentation/docusaurus-site/docs/additional/notices.md` (per-pipeline license paragraph), recording the exact license and any required attribution string. Copyleft components (GPL/LGPL) get their own sentence stating how they are invoked.
4. **Root `CLAUDE.md`**: add the pipeline to the Project Overview pipeline list **and** to the directory tree (Rule 11). The tree's box-drawing glyphs assert which directory is a parent's last child, so a new sibling left out reads as an assertion that it does not exist.
5. If the pipeline added a VPC subnet/endpoint requirement, update the "VPC Resource Usage by Feature" tables in the configuration reference, and the flag lists in `infra/lib/nestedStacks/pipelines/CLAUDE.md` and `.kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md`.

### Step 10: Validate

After creating all files, verify:

-   [ ] `lambda/` directory contains `__init__.py`, `customLogging/__init__.py`, and `customLogging/logger.py`
-   [ ] `vamsExecute` resolves inputs via `manifestHelper.resolve_pipeline_inputs()` — it does NOT index the event body for `inputS3AssetFilePath` or the output paths
-   [ ] `vamsExecute` forwards all resolved output paths (no hardcoded empty strings) and threads `assetId` / `databaseId`
-   [ ] Container preserves relative subdirectories in output keys using the threaded `assetId`
-   [ ] The container's support package is NOT named `utils` when the container also vendors upstream source (import-name collision)
-   [ ] `vamsSchema/pipeline.json` exists, carries no ARNs, and its `inputFileFilters.allow` matches the file types the container handles
-   [ ] A `requireTemplate: true` pipeline has a default template (auto-promoted only when the bundle ships exactly one)
-   [ ] Every per-run option the operator should control is a `tagSchema` tag with a `type`, a `label`, and a `description` — not a hardcoded value in the config body
-   [ ] Every `{{tag}}` in the config body is either declared in that template's `tagSchema` or a reserved system tag; no `tagKey` collides with a system tag name
-   [ ] In a `json` config body, typed tags (`integer`/`number`/`boolean`/`string-list`) are UNQUOTED and `string`/`enum` tags are quoted
-   [ ] A template's `overrides` uses only `inputFileArity`, `assetScope`, `metadataInputs`, `inputFileFilters`
-   [ ] The container reads its configuration via `manifestHelper.fetch_input_configuration()` and FAILS on a present-but-unparseable body rather than falling back to defaults (a silent fallback reports success while dropping every caller parameter)
-   [ ] `VamsSchemaRegistration` is wired in the nested stack with the correct `resourceOverrides`
-   [ ] Lambda handler paths in CDK match actual file locations in `backendPipelines/`
-   [ ] Restricted-partition rules (`infra/CLAUDE.md` Partition Portability 1, 10-12) hold, each with a paired commercial control
-   [ ] Step Functions state machine references correct Lambda ARNs
-   [ ] Container Dockerfile builds successfully
-   [ ] Container Dockerfile drops to a non-root `USER`, and every `COPY` of source that user reads is followed on the next line by `RUN chmod -R a+rX <path>` (`COPY --chown` alone is not sufficient)
-   [ ] Before `USER`, the Dockerfile gives that user every folder the container writes at run time, including the working directory of each subprocess it starts (upstream tools write relative to it). A working directory that holds root-owned upstream sources gets the user's group and mode `1775` (`chgrp <group> <dir> && chmod 1775 <dir>`) rather than a `chown`; see `backendPipelines/CLAUDE.md`, "A Non-Root Container Owns Every Folder It Writes"
-   [ ] Config flag name matches between config.json, config templates, config.ts interface, and the pipelineBuilder check
-   [ ] Backward-compatibility defaults + validation in `getConfig()`
-   [ ] Pipeline nested stack is imported and registered in pipelineBuilder-nestedStack.ts
-   [ ] `pipelineVamsLambdaFunctionName` is pushed to the array for pipeline registration
-   [ ] VPC builder updated in the condition blocks its subnet placement requires (none for a Lambda-only pipeline; sub-flag-keyed for an optional container branch; a service-endpoint gate when the container calls a service without an endpoint)
-   [ ] `openPipeline.py` (or `executeBatchJob.py`) registers the sub-execution and its log sources — the state-machine entry plus one container entry per Batch state (only the state the run is routed to when several states share one job definition) naming the group that job definition writes to (the pipeline's vended `/aws/vendedlogs/Pipelines/<Name><hash>` group for a Fargate job, `/aws/batch/job` for a GPU job with no log configuration) with `stageName` a module-level `*_STATE_NAME` literal — the builder spreads `...vendedBatchJobLogGroupEnvironment(containerLogGroup)` (Fargate) or `...batchJobLogGroupEnvironment()` (GPU) and sets `BATCH_JOB_DEFINITION_NAME`, and the pipeline is added to `infra/test/pipelines/batchLogRegistrationEnv{Fargate,Gpu}.test.ts` / `containerLogRegistrationEnvEcs.test.ts` with the entries asserted in `lambda/tests/test_manifest_refactor.py`
-   [ ] Sub-process and log sources registered from `openPipeline` (state-machine entry with `sourceType`/`label`; one container entry per Batch state (only the state the run is routed to when several states share one job definition) naming the group the job definition writes to — vended `/aws/vendedlogs/Pipelines/<Name><hash>` for Fargate, `/aws/batch/job` for GPU — with `logStreamPrefix "<jobDefinitionName>/default/"` and `stageName` = the ASL state name)
-   [ ] Registering lambda env: `ORCHESTRATION_BUS_NAME`, `vendedBatchJobLogGroupEnvironment(containerLogGroup)` (Fargate) or `batchJobLogGroupEnvironment()` (GPU), `BATCH_JOB_DEFINITION_NAME`; `grantPutEventsTo`
-   [ ] Pipeline added to `infra/test/pipelines/batchLogRegistrationEnvFargate.test.ts` / `batchLogRegistrationEnvGpu.test.ts` / `containerLogRegistrationEnvEcs.test.ts` (env present; every `*_STATE_NAME` literal is a key of the synthesized ASL `States`), and `lambda/tests/test_manifest_refactor.py` asserts the emitted `logGroupArn` passes `CLOUDWATCH_LOG_GROUP_ARN` and `logStreamPrefix` passes `LOG_STREAM_NAME`
-   [ ] `suppressCdkNagLambda` and CDK Nag suppressions with justified reasons on all resources; a role's default policy (`.../DefaultPolicy/Resource`) is suppressed with `addRoleDefaultPolicySuppressionsByPath`, which pre-created VAMS stack roles need (infra/CLAUDE.md)
-   [ ] Documentation updated: configuration-reference.md, pipelines page, overview table and VPC chart, features.md (row + count), sidebars.ts, root CLAUDE.md, NOTICE.md + additional/notices.md for licensed dependencies

**After deploying**, confirm registration actually landed — a malformed bundle can fail to import while
the deployment still reports success:

```bash
vamscli pipeline get -d GLOBAL -p {pipelineId} --json-output
vamscli pipeline template list -d GLOBAL -p {pipelineId}
```

## Workflow

1. Gather requirements from the user (or parse from $ARGUMENTS)
2. Determine pipeline category and processing type; pick a reference pipeline to copy from
3. Create all backend pipeline files (lambda + container)
4. Wire sub-process/log registration (producer helper, env, tests)
5. Author the `vamsSchema/` registration bundle (pipeline.json, optional workflow.json + templates) — including a `tagSchema` per template for the per-run execution options the operator should control
6. Create CDK infrastructure (construct, nested stack, lambda builder) and wire `VamsSchemaRegistration`
7. Register in pipelineBuilder-nestedStack.ts and update the VPC builder
8. Add config flag (interface, getConfig defaults/validation, ALL templates, config.json)
9. Update documentation and steering docs
10. Summarize created files and next steps

## User Request

$ARGUMENTS
