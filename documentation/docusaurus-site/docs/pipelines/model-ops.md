# ModelOps (VNTANA) Pipeline

The ModelOps pipeline integrates the VNTANA Intelligent 3D Optimization Engine for automated 3D model optimization, conversion, and preparation for web viewing. It is a licensed third-party product that runs as a container on Amazon Elastic Container Service (Amazon ECS) with AWS Fargate, orchestrated by AWS Step Functions.

## Overview

| Property                     | Value                                                                             |
| ---------------------------- | --------------------------------------------------------------------------------- |
| **Pipeline IDs**             | `vntana-model-ops-to-usdz`, `vntana-model-ops-to-glb`, `vntana-model-ops-to-gltf` |
| **Configuration flag**       | `app.pipelines.useModelOps.enabled`                                               |
| **Execution type**           | Lambda (asynchronous with callback)                                               |
| **Compute**                  | Amazon ECS on AWS Fargate (2 vCPU, 16 GB memory)                                  |
| **Supported input formats**  | `.glb`, `.gltf`, `.fbx`, `.obj`, `.stl`, `.ply`, `.usd`, `.usdz`, `.dae`, `.abc`  |
| **Supported output formats** | `.usdz`, `.glb`, `.gltf`                                                          |
| **Timeout**                  | 5 hours                                                                           |

:::warning[Licensed product]
VNTANA ModelOps is a commercial product that requires a valid subscription. The container image must be provided as an Amazon ECR image URI. Contact VNTANA for licensing information.
:::

## Architecture

```mermaid
flowchart LR
    A[VAMS Workflow] --> B[vamsExecute Lambda]
    B --> C[openPipeline Lambda]
    C --> D[Step Functions]
    D --> E[constructPipeline Lambda]
    E --> F[Amazon ECS RunTask<br/>AWS Fargate]
    F --> G[VNTANA ModelOps Container]
    G --> H[pipelineEnd Lambda]
    H --> I[Optimized 3D model<br/>in Amazon S3]
```

The pipeline follows the standard VAMS container pipeline pattern:

1. **constructPipeline Lambda** -- Builds the pipeline definition with input and output Amazon S3 paths and container commands.
2. **Amazon ECS RunTask** -- Runs the VNTANA container as an AWS Fargate task in private subnets with internet egress for AWS Marketplace metering.
3. **pipelineEnd Lambda** -- Closes the pipeline and sends the callback to the VAMS workflow.

## Configuration

Add the following to your `config.json` under `app.pipelines`:

```json
{
    "app": {
        "pipelines": {
            "useModelOps": {
                "enabled": true,
                "ecrContainerImageURI": "your-ecr-image-uri",
                "autoRegisterWithVAMS": true
            }
        }
    }
}
```

| Option                 | Default    | Description                                                                         |
| ---------------------- | ---------- | ----------------------------------------------------------------------------------- |
| `enabled`              | `false`    | Enable or disable the pipeline deployment.                                          |
| `ecrContainerImageURI` | (required) | The Amazon ECR container image URI for the VNTANA ModelOps container.               |
| `autoRegisterWithVAMS` | `true`     | Automatically register conversion pipelines and workflows with VAMS at deploy time. |

## Prerequisites

-   **VNTANA license** -- A valid VNTANA subscription is required. The container image must be accessible from your AWS account.
-   **Internet access** -- The container requires internet access for AWS Marketplace metering API communication. The ECS cluster deploys in private subnets with a NAT Gateway.
-   **VPC with private subnets** -- When using an external VPC, provide private subnet IDs in the VPC configuration for the ECS cluster.
-   **Container image** -- The `ecrContainerImageURI` must point to a valid container image.
-   **Asset buckets in the deployment Region** -- The VNTANA container reads the input and writes the output through its own AWS SDK, which VAMS does not control, so the pipeline processes assets in the deployment Region only. An execution whose input or output bucket is in another Region fails before the task is started, with a cause naming the pipeline as same-Region only ([External S3 setup](../deployment/external-s3-setup.md#pipelines-and-cross-region-inputs)).

For the file of a single-file asset (an asset created on one existing Amazon S3 object before v2.7 and not yet converted to a folder by the upgrade step `assetLocationFileToFolder`), and for an input whose launch version is no longer the current one, the container reads the run's own copy of the file in the auxiliary bucket, under `pipelines/modelops.staged-inputs/`, which VAMS deletes when the run ends. That folder holds only the one file, so its companion files, such as a `.gltf` file's external buffers and textures, are not available to the container.

:::warning[Verify where your container writes its output before running a same-format conversion]
VAMS supplies the container two configuration blocks: `state`, which describes the **input** file and
carries the folder it is read from (the file's own directory, or the folder of the run's copy described
above), and `output`, which carries the destination — the workflow's output prefix plus an `optimized`
folder for a conversion whose output format matches its input.

Which block a given VNTANA container build reads is part of that container's contract, and VAMS cannot
determine it. The distinction only matters in one case, and it matters a great deal there: for a
conversion whose **output format equals its input format**, a container that derives its destination from
`state` resolves onto the source object itself, adding a new version of the operator's own file rather
than writing a separate artifact. A container that reads `output` writes to the `optimized` folder and
leaves the source untouched.

Before running a same-format conversion (for example `vntana-model-ops-to-glb` on a `.glb` input) on
assets you care about, determine your container's behaviour on data you do not: run the conversion on
an asset created for the purpose and list its files afterwards. A new version of the source file means
your build reads `state`; a new file in the `optimized` folder means it reads `output`. Conversions between
**different** formats are unaffected, because the output object has a different key from its source
whichever block is used.
:::

## Registered workflows

When `autoRegisterWithVAMS` is `true`, the following pipelines and workflows are automatically registered at deploy time:

| Pipeline ID                | Output format | Description                                                                                |
| -------------------------- | ------------- | ------------------------------------------------------------------------------------------ |
| `vntana-model-ops-to-usdz` | `.usdz`       | Optimize and convert 3D models to USDZ for Apple AR Quick Look and other USD-based viewers |
| `vntana-model-ops-to-glb`  | `.glb`        | Optimize and convert 3D models to GLB for web viewing and real-time applications           |
| `vntana-model-ops-to-gltf` | `.gltf`       | Optimize and convert 3D models to GLTF with separate binary and texture files              |

All registered pipelines accept any supported input file format (`.all`) and operate as asynchronous pipelines with callback enabled. The task timeout is set to 4 hours per conversion job.

## VNTANA optimization capabilities

The VNTANA engine provides the following optimization modules, configured through the template configuration body the run uses:

-   **Mesh decimation** -- Reduces polygon count while preserving visual quality.
-   **Texture optimization** -- Compresses and resizes textures for target delivery platforms.
-   **LOD generation** -- Creates multiple levels of detail for progressive loading.
-   **Surface smoothing** -- Smooths mesh surfaces after decimation.
-   **Normal generation** -- Generates vertex normals for models that lack them.
-   **Animation preservation** -- Maintains skeletal and morph target animations during conversion.

:::info[Template-based configuration]
VNTANA supports its own optimization templates, supplied in the configuration body of the VAMS pipeline template the run uses. A VNTANA template defines a sequence of optimization and conversion modules with per-module settings. Refer to the VNTANA documentation for the full template schema and available options.

Deployment registers one VAMS pipeline template per output format (`model-ops-to-glb`, `model-ops-to-gltf`, `model-ops-to-usdz`), each carrying only its `outputType`. Selecting a template is mandatory for this pipeline (`systemConfig.requireTemplate` is `true`). To supply a VNTANA optimization template, either register a pipeline template whose configuration body carries it, or override the selected template's body for a single run -- the pipeline permits a per-run override (`systemConfig.allowCustomTemplateOverride` is `true`).
:::

## AWS Marketplace integration

The ModelOps container integrates with AWS Marketplace for usage tracking. The container IAM roles include permissions for `aws-marketplace:RegisterUsage` and `aws-marketplace:MeterUsage`. Ensure the AWS Marketplace subscription is active in the deployment account before running the pipeline.

:::warning[Partition availability]
AWS Marketplace product availability differs by partition. A subscription is bought and metered in the
partition it is offered in, and a container obtained through AWS Marketplace in the commercial partition
is not automatically available in AWS GovCloud (US) or the AWS European Sovereign Cloud — the Marketplace
listing, the metering API, and the vendor's own distribution all have to support the target partition.
Confirm availability with the vendor before enabling this pipeline in a restricted partition. VAMS does
not block the configuration, because whether a given subscription is available is a fact about the
listing rather than about the deployment: with no reachable image or metering endpoint the pipeline
deploys and then fails when a job runs.
:::

## Related pages

-   [Pipeline overview](overview.md)
-   [RapidPipeline](rapidpipeline.md)
-   [Custom pipelines](custom-pipelines.md)
-   [Deployment configuration](../deployment/configuration-reference.md)
