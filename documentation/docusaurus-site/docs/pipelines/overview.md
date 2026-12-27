# Pipeline System Overview

VAMS provides a configurable pipeline system for processing visual assets through automated workflows. Pipelines are modular processing steps that transform, analyze, or generate previews from files stored in VAMS. They execute within orchestrated workflows powered by AWS Step Functions and can be triggered manually, via API, or automatically on file upload.

## Core Concepts

### What Are Pipelines?

A pipeline is a registered processing unit that accepts input files from Amazon S3, performs a specific operation (such as format conversion, metadata extraction, or preview generation), and writes output back to Amazon S3. Each pipeline is defined by its execution type, supported file formats, and compute requirements. VAMS ships with several built-in pipelines and also supports registering custom pipelines.

### Pipeline Execution Types

VAMS supports four pipeline execution types, each suited for different processing patterns:

| Execution Type    | Invocation                                                       | Callback                      | Best For                                |
| :---------------- | :--------------------------------------------------------------- | :---------------------------- | :-------------------------------------- |
| **Lambda**        | Synchronous or asynchronous invocation of an AWS Lambda function | Immediate response            | Lightweight operations under 15 minutes |
| **SQS**           | Asynchronous message to an Amazon SQS queue                      | AWS Step Functions Task Token | Decoupled, long-running workloads       |
| **EventBridge**   | Asynchronous event to an Amazon EventBridge bus                  | AWS Step Functions Task Token | Event-driven architectures and fan-out  |
| **DeadlineCloud** | Asynchronous job submission to an AWS Deadline Cloud queue       | AWS Step Functions Task Token | Render-farm and batch job submission    |

:::info[Task Token Callbacks]
SQS, EventBridge, and Deadline Cloud pipelines are always asynchronous. They use AWS Step Functions Task Tokens to signal completion back to the orchestrating workflow. The workflow pauses until the pipeline sends a success or failure callback. Deadline Cloud always requires the callback.
:::

:::note[Deadline Cloud availability]
The Deadline Cloud execution type is available only when the deployment sets `app.pipelines.deadlineCloudExecutionTypeEnabled`. It is unavailable in the AWS GovCloud and European Sovereign Cloud partitions.
:::

### Pipeline Lifecycle

Every pipeline follows a consistent lifecycle from registration through execution:

```mermaid
flowchart LR
    A[Create Pipeline] --> B[Add to Workflow]
    B --> C[Execute Workflow]
    C --> D[Step Functions Orchestration]
    D --> E[Pipeline Processing]
    E --> F[Output to S3]
    F --> G[Process Output Step]
    G --> H[Register Results in VAMS]
```

1. **Create** -- Register a pipeline in VAMS with its execution type, supported formats, and compute target.
2. **Add to Workflow** -- Attach one or more pipelines to a VAMS workflow. Workflows define the execution order and pass data between pipeline steps.
3. **Execute** -- Trigger the workflow manually, via API, or automatically on file upload. AWS Step Functions orchestrates the execution.
4. **Process** -- The pipeline reads input from Amazon S3, performs its operation, and writes output to the designated S3 path.
5. **Output** -- The workflow's process-output step picks up generated files and registers them in VAMS (new files, previews, metadata).

## Pipeline Execution Flow

The following diagram shows how a workflow execution moves through the VAMS pipeline system:

```mermaid
sequenceDiagram
    participant User as User / S3 Event
    participant API as VAMS API
    participant SFN as AWS Step Functions
    participant VE as vamsExecute Lambda
    participant CP as constructPipeline Lambda
    participant Compute as Compute Target<br/>(Lambda / Batch / SQS)
    participant S3 as Amazon S3
    participant PO as Process Output Step

    User->>API: Trigger Workflow
    API->>SFN: Start Execution
    SFN->>VE: Invoke vamsExecute
    VE->>CP: Forward with S3 paths (files, preview, metadata, results)
    CP->>Compute: Submit job with definition
    Compute->>S3: Read input files
    Compute->>S3: Write output files to the asset prefixes
    Compute->>S3: Write results files to the results prefix<br/>(execution.status.json when the pipeline decides FAILED)
    Compute->>SFN: Task Token callback (async)
    SFN->>PO: Process output files and results
    PO->>API: Register outputs and results rows in VAMS
    PO->>API: Record the execution FAILED when execution.status.json says so
```

### Which file version a pipeline reads

Every built-in pipeline reads its input file at the version the execution selected or recorded at launch. When you pick a file version on the execute form, or name a `versionId` in `vamscli workflow execute --input-files`, the pipeline processes that version. When you pick none, it processes the version that was current when the execution started, so a newer upload that arrives while the job waits for compute does not change the result. A later workflow step reads the earlier step's output at the version that step wrote.

-   A file in an unversioned bucket is read as it is when the pipeline runs. A file written before the bucket's versioning was enabled is read at that original version even after newer uploads.
-   If the selected version is deleted before the pipeline reads it, the execution fails with a message naming the file and the version. It does not fall back to the current version.
-   Files the input references, such as glTF buffers, OBJ materials and USD layers, are read at their current version.
-   The ModelOps pipeline reads a version that is no longer current from a temporary copy in the auxiliary bucket. The copy is deleted when the run ends, and a copy left by a run that stopped abnormally expires after a day.
-   A preview pipeline (3D Preview Thumbnail, Media Preview Thumbnail, Potree Point Cloud Viewer) run on an older version writes that version's preview for the file. When two runs on different versions of one file finish, the preview of the run that finished last is the one shown.

## Built-in Pipelines

VAMS includes the following built-in pipelines, each controlled by a configuration flag in `config.json`:

| Pipeline                                                                                           | Config Flag                                            | Description                                                                                                                                                                                                                                                         | Supported Formats                                                                                                                                                                                                                  | Compute                                                                               | VPC Required                       |
| :------------------------------------------------------------------------------------------------- | :----------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------ | :--------------------------------- |
| [3D Basic Conversion](3d-conversion.md)                                                            | `useConversion3dBasic`                                 | Convert 3D models between formats, with unit and up-axis options; XYZ, `.usd`, FBX and STEP are input only                                                                                                                                                          | STL, OBJ, PLY, GLTF, GLB, XYZ, USD, USDA, USDC, USDZ, DAE, 3MF, OFF, FBX, STEP (opt-in)                                                                                                                                            | Lambda; AWS Batch on Fargate (opt-in `batchTier`)                                     | Only for the Batch tier            |
| [SYSTEM - GenAI Metadata Generation](system-genai-metadata.md) (`SYSTEM - GenAI`)                  | `useSystemGenAiMetadata`                               | Extract the attributes stored on every uploaded file (`sys_*` and `ext_*`) always; describe and classify it with Amazon Bedrock (`genai_*`) when the GenAI layer is on; one embedding per file version when vector search is enabled                                | Any file: dedicated handling for images, video, audio, PDF, text, CSV, Word, PowerPoint, Excel, 3D Tiles, meshes, USD, CAD, point clouds, splats, IFC; a generic probe (image, media container, zip/tar, text) for everything else | AWS Lambda (container images); AWS Batch (Fargate) renderer with `useFargateRenderer` | No (Yes with `useFargateRenderer`) |
| [SYSTEM - GenAI Asset Summary](system-genai-metadata.md#asset-summary-workflow) (`SYSTEM - GenAI`) | `useSystemGenAiMetadata` (with `useGenAiAnalysis`)     | Describe a whole asset or a folder with Amazon Bedrock from its files' generated descriptions, and write the asset's `genai_asset_*` metadata                                                                                                                       | Any asset or folder whose files the metadata pipeline described                                                                                                                                                                    | AWS Lambda                                                                            | No                                 |
| [Coordinate Transform](coordinate-transform.md)                                                    | `useConversionCoordinateTransform`                     | Reproject point clouds between coordinate reference systems                                                                                                                                                                                                         | E57, LAS, LAZ                                                                                                                                                                                                                      | AWS Batch (Fargate)                                                                   | Yes                                |
| [COG Conversion](cog-conversion.md)                                                                | `useCogConversion`                                     | Convert a georeferenced TIFF into a Cloud Optimized GeoTIFF in EPSG:3857 for the Search map                                                                                                                                                                         | TIF, TIFF                                                                                                                                                                                                                          | AWS Batch (Fargate)                                                                   | Yes                                |
| [Potree Point Cloud Viewer](potree-viewer.md)                                                      | `usePreviewPcPotreeViewer`                             | Convert point clouds to Potree octree format                                                                                                                                                                                                                        | E57, PLY, LAS, LAZ                                                                                                                                                                                                                 | AWS Batch (Fargate)                                                                   | Yes                                |
| [3D Preview Thumbnail](3d-thumbnail.md) (`SYSTEM - Preview`)                                       | `usePreview3dThumbnail`                                | Generate animated GIF/static image previews for 3D files                                                                                                                                                                                                            | PLY, STL, OBJ, GLB, GLTF, FBX, DRC, OFF, 3MF, DAE, LAS, LAZ, E57, PTX, PTS, PCD, STP, STEP, USD, USDA, USDC, USDZ, SPZ, SOG, SPLAT, KSPLAT, LCC, LCC2                                                                              | AWS Batch (Fargate)                                                                   | Yes                                |
| [Media Preview Thumbnail](3d-thumbnail.md#media-formats) (`SYSTEM - Preview`)                      | `useMediaPreviews`                                     | Generate JPEG previews for large images, TGA and TIFF files, and animated GIF previews for video; an image under 5 MiB that the web already shows as its own preview gets none. Runs on the 3D Preview Thumbnail container. Off by default; requires the Global VPC | PNG, JPG, JPEG, GIF, WEBP, BMP, TGA, TIF, TIFF, MP4, M4V, MOV, MKV, WEBM, AVI, WMV, MPG, MPEG, MTS, M2TS                                                                                                                           | AWS Batch (Fargate)                                                                   | Yes                                |
| [Gaussian Splatting](gaussian-splatting.md)                                                        | `useSplatToolbox`                                      | Generate 3D Gaussian splats from images/video                                                                                                                                                                                                                       | ZIP (images), MP4, MOV                                                                                                                                                                                                             | AWS Batch (GPU)                                                                       | Yes                                |
| [Video SOP/BOM Extraction](video-sop-bom.md)                                                       | `useGenAiVideoSopBom`                                  | Transcribe 1-4 narrated teardown videos and derive a step-by-step SOP, an LCA bill of materials, a lab summary, and verification key frames                                                                                                                         | MP4, MOV, M4V, WEBM, MKV                                                                                                                                                                                                           | AWS Batch (Fargate)                                                                   | Yes                                |
| [GenAI CAD STEP Agent](genai-cad-step-agent.md)                                                    | `useGenAiCadStepAgent`                                 | Create or modify a CAD STEP file from a prompt with a Strands agent (Amazon Bedrock or OpenAI model), with optional internet research and an outcome report                                                                                                         | STP, STEP (modify); none (generate)                                                                                                                                                                                                | Amazon Bedrock AgentCore Runtime or AWS Batch (Fargate)                               | Yes                                |
| [Image to 3D](image-to-3d.md)                                                                      | `useImageTo3d`                                         | Generate a textured 3D mesh from a photograph with a selectable open-weight model or a Blender agent, with optional cleanup, colour and print-readiness stages to a watertight, manifold STL                                                                        | PNG, JPG, JPEG                                                                                                                                                                                                                     | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA Cosmos Predict](nvidia-cosmos-predict.md)                                                  | `useNvidiaCosmos.modelsPredict`                        | Generate videos from text or image/video input using Cosmos-Predict2.5 world foundation models in 2B and 14B sizes, in Text2World and Video2World modes                                                                                                             | Text2World: text only; Video2World: MP4, MOV, JPG, JPEG, PNG, WEBP                                                                                                                                                                 | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA Cosmos Reason](nvidia-cosmos-reason.md)                                                    | `useNvidiaCosmos.modelsReason`                         | Analyze video content and generate text-based analysis, captions, and reasoning using Cosmos-Reason2 (2B, 8B) Vision Language Models                                                                                                                                | MP4, MOV                                                                                                                                                                                                                           | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA Cosmos Transfer](nvidia-cosmos-transfer.md)                                                | `useNvidiaCosmos.modelsTransfer`                       | Transform videos with control signal conditioning using Cosmos-Transfer2.5-2B for style transfer and video-to-video transformation                                                                                                                                  | MP4, MOV, AVI (source video); edge, depth, seg, vis (control signals)                                                                                                                                                              | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA Cosmos 3](nvidia-cosmos-3.md)                                                              | `useNvidiaCosmos3`                                     | Omnimodal world-model generation (text/image → image/video) using Cosmos3-Nano (16B) and Cosmos3-Super (64B) models with text2image, text2video, and image2video modes                                                                                              | Text modes: text only; Image2Video: JPG, JPEG, PNG                                                                                                                                                                                 | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA FoundationFlow](nvidia-foundationflow.md)                                                  | `useNvidiaCosmos.modelsSceneFlow`                      | Estimate dense metric 3D scene flow between two RGB-D frames with NVIDIA FoundationFlow (non-commercial licence)                                                                                                                                                    | ZIP bundle, or PNG/JPG, 16-bit PNG/NPY depth and camera matrix                                                                                                                                                                     | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA Gr00t Fine-Tuning](nvidia-gr00t-finetune.md)                                               | `useNvidiaGr00t`                                       | Fine-tune NVIDIA GR00T-N1.5-3B embodied AI model on custom LeRobot v2.1 robot manipulation datasets with LoRA or full fine-tuning support                                                                                                                           | LeRobot v2.1 dataset (asset-level)                                                                                                                                                                                                 | AWS Batch (GPU)                                                                       | Yes                                |
| [NVIDIA Isaac Lab Training](nvidia-isaac-lab.md)                                                   | `useIsaacLabTraining`                                  | NVIDIA Isaac Lab reinforcement learning training and evaluation for robotic simulation                                                                                                                                                                              | Custom simulation configs                                                                                                                                                                                                          | AWS Batch (GPU)                                                                       | Yes                                |
| [RapidPipeline](rapidpipeline.md)                                                                  | `useRapidPipeline.useEcs` or `useRapidPipeline.useEks` | Optimize and convert 3D models with the licensed DGG RapidPipeline engine                                                                                                                                                                                           | GLB, GLTF, OBJ, FBX, STL, PLY, USD, USDZ, DAE, ABC                                                                                                                                                                                 | Amazon ECS (Fargate) or Amazon EKS                                                    | Yes                                |
| [Zip Archive](zip-archive.md) (`SYSTEM - Utility`)                                                 | `app.pipelines.useZipDownloads.enabled`                | Stream files, folders, or a whole asset into a zip (ZIP64), tar, or tar.gz archive for Download as Zip, or into the asset as a new file                                                                                                                             |
| [ModelOps](model-ops.md)                                                                           | `useModelOps`                                          | Optimize and convert 3D models with the licensed VNTANA Intelligent 3D Optimization Engine                                                                                                                                                                          | GLB, GLTF, OBJ, FBX, STL, PLY, USD, USDZ, DAE, ABC                                                                                                                                                                                 | Amazon ECS (Fargate)                                                                  | Yes                                |

:::note[Licensed container pipelines]
RapidPipeline and ModelOps run third-party container images that require a subscription from the vendor. Supply the image through the pipeline's `ecrContainerImageURI` option as an Amazon ECR image URI. See [RapidPipeline](rapidpipeline.md) and [ModelOps](model-ops.md) for licensing details and prerequisites.
:::

### System pipelines

The rows whose category begins with `SYSTEM - ` are [system pipelines](system-pipelines.md): shipped and owned by the deployment, read-only through the API and web interface except for their `enabled` switches and template content, and re-asserted from their `vamsSchema` bundles on every deployment that revises them.

## Pipeline Configuration

All built-in pipelines are configured through the CDK deployment configuration file at `infra/config/config.json` under the `app.pipelines` section.

### Common Configuration Options

Every built-in pipeline supports the following configuration options:

| Option                                | Type    | Description                                                                                                                                                                          |
| :------------------------------------ | :------ | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `enabled`                             | boolean | Whether to deploy this pipeline's infrastructure during CDK deployment.                                                                                                              |
| `autoRegisterWithVAMS`                | boolean | Automatically register the pipeline and its workflow in the global VAMS database during deployment. When enabled, the pipeline is available immediately without manual registration. |
| `autoRegisterAutoTriggerOnFileUpload` | boolean | Automatically trigger the pipeline when matching files are uploaded to VAMS. Requires `autoRegisterWithVAMS` to also be enabled.                                                     |

:::tip[Auto-Registration]
When `autoRegisterWithVAMS` is enabled, the CDK deployment creates a custom resource that invokes the pipeline's registration Lambda function. This registers both the pipeline definition and an associated workflow in the global VAMS database so that users can execute the pipeline immediately after deployment.
:::

### Example Configuration

```json
{
    "app": {
        "pipelines": {
            "useConversion3dBasic": {
                "enabled": true,
                "autoRegisterWithVAMS": true
            },
            "usePreviewPcPotreeViewer": {
                "enabled": true,
                "autoRegisterWithVAMS": true,
                "autoRegisterAutoTriggerOnFileUpload": true
            }
        }
    }
}
```

### VPC and Network Requirements

Pipelines that run containers on AWS Batch, Amazon ECS, or Amazon EKS require a VPC. When any VPC-requiring pipeline is enabled, `app.useGlobalVpc.enabled` must be set to `true` — VAMS does not enable it automatically, and configuration validation fails with an error listing the offending features if it is left `false`. A pipeline that runs only on AWS Lambda needs no VPC: its functions join the VPC only when `app.useGlobalVpc.useForAllLambdas` is `true`. With the VPC enabled, the VPC builder provisions the subnets, security groups, and VPC interface endpoints that each enabled pipeline needs.

This chart is the single source of truth for per-pipeline networking requirements. The [Network Architecture](../architecture/networking.md) page references it rather than duplicating the list, so when a pipeline is added or changed, only this table needs updating.

All container pipelines share a common set of interface endpoints: **AWS Batch**, **Amazon ECR API**, and **Amazon ECR Docker** (created whenever any container pipeline is enabled). The **Additional VPC Interface Endpoints** column lists endpoints required _beyond_ that shared set.

Each pipeline also takes IP addresses for its tasks or instances. The figures for every pipeline, and the VPC range and subnet sizes they add up to, are in [CIDR and IP Address Planning](../architecture/networking.md#cidr-and-ip-address-planning).

| Pipeline                                | VPC Required                       | Compute Target                                                                                                                                    | Additional VPC Interface Endpoints                                                                                                                             |
| :-------------------------------------- | :--------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------ | :------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3D Basic Conversion                     | No (Yes with `batchTier`)          | AWS Lambda; AWS Batch (Fargate) tier; native CAD on AWS Batch GPU instances (EC2) with `nvidiaCadConverter`, or Fargate with `cpuOnlyWithLicense` | Amazon ECS, ECS Agent and ECS Telemetry for native CAD on GPU instances only (isolated subnets); otherwise — (in the isolated subnets with `useForAllLambdas`) |
| SYSTEM - GenAI Metadata Generation      | No (Yes with `useFargateRenderer`) | AWS Lambda container images; AWS Batch (Fargate) renderer when `useSystemGenAiMetadata.useFargateRenderer` is `true`                              | Amazon Bedrock Runtime¹                                                                                                                                        |
| Coordinate Transform                    | Yes                                | AWS Batch (Fargate)                                                                                                                               | — (shared Batch/ECR endpoints only)                                                                                                                            |
| COG Conversion                          | Yes                                | AWS Batch (Fargate)                                                                                                                               | — (shared Batch/ECR endpoints only)                                                                                                                            |
| Zip Archive (system)                    | Yes                                | AWS Batch (Fargate)                                                                                                                               | — (shared Batch/ECR endpoints only)                                                                                                                            |
| Potree Point Cloud Viewer               | Yes                                | AWS Batch (Fargate)                                                                                                                               | — (shared Batch/ECR endpoints only)                                                                                                                            |
| 3D Preview Thumbnail                    | Yes                                | AWS Batch (Fargate)                                                                                                                               | — (shared Batch/ECR endpoints only)                                                                                                                            |
| Media Preview Thumbnail                 | Yes                                | AWS Batch (Fargate)                                                                                                                               | — (shared Batch/ECR endpoints only)                                                                                                                            |
| Video SOP/BOM Extraction                | Yes                                | AWS Batch (Fargate)                                                                                                                               | Amazon Bedrock Runtime, Amazon Transcribe³                                                                                                                     |
| GenAI CAD STEP Agent                    | Yes                                | Amazon Bedrock AgentCore Runtime or AWS Batch (Fargate)                                                                                           | AgentCore runtime: Amazon Bedrock AgentCore⁴; Fargate runtime: Amazon ECS                                                                                      |
| Gaussian Splatting                      | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon ECS                                                                                                                                                     |
| Image to 3D                             | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon EFS, Amazon ECS                                                                                                                                         |
| NVIDIA Cosmos (Predict/Reason/Transfer) | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon EFS, Amazon ECS                                                                                                                                         |
| NVIDIA Cosmos 3                         | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon EFS, Amazon ECS                                                                                                                                         |
| NVIDIA FoundationFlow                   | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon EFS, Amazon ECS                                                                                                                                         |
| NVIDIA Gr00t Fine-Tuning                | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon EFS, Amazon ECS                                                                                                                                         |
| NVIDIA Isaac Lab Training               | Yes                                | AWS Batch (GPU)                                                                                                                                   | Amazon ECS, Amazon ECS Agent, Amazon ECS Telemetry                                                                                                             |
| RapidPipeline                           | Yes                                | Amazon ECS (Fargate) or Amazon EKS                                                                                                                | Amazon ECS²                                                                                                                                                    |
| ModelOps                                | Yes                                | Amazon ECS (Fargate)                                                                                                                              | Amazon ECS²                                                                                                                                                    |

¹ The Amazon Bedrock Runtime endpoint is created when all Lambda functions run in the VPC (`useGlobalVpc.useForAllLambdas`) and either the SYSTEM GenAI metadata pipeline or `app.vectorSearch.enabled` is on, and also whenever `app.vectorSearch.enabled` is on and the search Lambda functions are placed in the VPC (provisioned Amazon OpenSearch, a private Serverless collection, or `useForAllLambdas`). It is not tied to the Fargate renderer. Deployments that import a VPC with `addVpcEndpoints: false` must supply a `bedrock-runtime` interface endpoint themselves. The same endpoint is also created, independently of `useForAllLambdas`, whenever Video SOP/BOM Extraction is enabled (³); the callers share one endpoint.

² RapidPipeline and ModelOps containers run in private subnets with internet egress so they can reach the AWS Marketplace metering API. Enabling either pipeline adds public and private subnets to the VAMS VPC; when importing an external VPC, supply both public and private subnet IDs in `app.useGlobalVpc`, or configuration validation fails.

³ Amazon Bedrock Runtime and Amazon Transcribe endpoints are created whenever Video SOP/BOM Extraction is enabled: its container calls both services from the isolated subnets, which have no other route to them.

⁴ The Amazon Bedrock AgentCore endpoint is created only when the CAD STEP agent uses the `agentcore` runtime **and** all Lambda functions run in the VPC (`useGlobalVpc.useForAllLambdas`). On the `fargate` runtime the agent container runs in private subnets with internet egress for its research tools, which adds public and private subnets and a NAT gateway per Availability Zone.

:::info[Endpoint placement and ECS consolidation]
Pipeline interface endpoints are placed in the isolated subnets, except the Amazon ECS endpoint, which is placed in private subnets for the container pipelines that need egress (GenAI CAD STEP Agent on Fargate, Gaussian Splatting, NVIDIA Cosmos, NVIDIA FoundationFlow, NVIDIA Cosmos 3, NVIDIA Gr00t, Image to 3D, RapidPipeline, ModelOps) and in isolated subnets for Isaac Lab Training and for the 3D Basic Conversion native CAD converter on GPU instances (which also add the Amazon ECS Agent and Amazon ECS Telemetry endpoints). The AWS Fargate pipelines in isolated subnets (the 3D Basic Conversion AWS Batch tier, Coordinate Transform, COG Conversion, Potree Point Cloud Viewer, 3D Preview Thumbnail and Media Preview Thumbnail, the SYSTEM GenAI metadata pipeline's Fargate renderer, Video SOP/BOM Extraction, Zip Archive) do not use the Amazon ECS endpoint, which serves the ECS agent on EC2-launch-type container instances. Only one Amazon ECS interface endpoint can exist per VPC when private DNS is enabled, so VAMS consolidates ECS endpoint subnets across pipeline types — private subnets take priority over isolated subnets when both are needed. Amazon ECS Agent and Amazon ECS Telemetry are distinct services from Amazon ECS and do not conflict with that single ECS endpoint.
:::

:::warning[VPC Endpoint Costs]
Enabling VPC-required pipelines creates several VPC interface endpoints, each of which incurs hourly charges. Review the [Configuration Guide](../deployment/configuration-reference.md) for details on VPC endpoint management.
:::

:::note[Inputs in an asset bucket in another Region]
Whether a pipeline can process an asset whose bucket is in another Region depends on its compute placement and on who owns the code that reads Amazon S3. The Lambda pipelines (3D Basic Conversion, the SYSTEM GenAI metadata pipeline's Lambda functions), the VAMS-owned containers in **private** subnets (Gaussian Splatting, NVIDIA Cosmos, FoundationFlow, Cosmos 3, Gr00t, Isaac Lab Training) and the GenAI CAD STEP Agent (on Amazon Bedrock AgentCore outside the VPC, or on AWS Batch in private subnets) address each asset bucket in the Region the workflow manifest names (`bucketRegion`); the pipelines whose AWS Batch compute runs in **isolated** subnets (Coordinate Transform, Potree Point Cloud Viewer, 3D Preview Thumbnail, Video SOP/BOM Extraction, the SYSTEM GenAI metadata Fargate renderer) read such inputs through the cross-Region Amazon S3 interface endpoint the VPC builder creates for each bucket Region (`app.useGlobalVpc.addCrossRegionS3Endpoints`, on by default), and their `vamsExecute` function fails the execution before submitting the job when an input is in a Region that has no such endpoint; RapidPipeline and ModelOps run third-party container images whose own SDK reads and writes Amazon S3, so they are same-Region only and their `vamsExecute` function rejects a cross-Region input or output bucket. The per-pipeline support table, and the procedure for moving an isolated-subnet pipeline to private subnets when the endpoint is unavailable, are described in [External S3 setup](../deployment/external-s3-setup.md#pipelines-and-cross-region-inputs).
:::

## Pipeline S3 Output Paths

![Asset Auxiliary Pipeline Flow](/img/asset_auxiliary_pipeline.jpeg)

The workflow orchestrator generates specific S3 paths for each pipeline step. Understanding these paths is important for custom pipeline development and troubleshooting.

| Path Variable                          | Target Bucket             | Purpose                                                                                                                                                   | Versioned |
| :------------------------------------- | :------------------------ | :-------------------------------------------------------------------------------------------------------------------------------------------------------- | :-------- |
| `outputS3AssetFilesPath`               | Asset bucket              | File-level outputs: new files, file previews (`.previewFile.*`)                                                                                           | Yes       |
| `outputS3AssetPreviewPath`             | Asset bucket              | Asset-level preview images (whole-asset representative image)                                                                                             | Yes       |
| `outputS3AssetMetadataPath`            | Asset bucket              | Metadata and attribute files produced by the pipeline                                                                                                     | Yes       |
| `outputS3AssetResultsPath`             | Asset bucket (run prefix) | Results that are recorded on the execution rather than written to the asset; `execution.status.json` is reserved for a pipeline-reported `FAILED` outcome | n/a       |
| `inputOutputS3AssetAuxiliaryFilesPath` | Auxiliary bucket          | Temporary working files or special non-versioned viewer data                                                                                              | No        |

:::note[Output Path Distinction]
`outputS3AssetFilesPath` is for file-level outputs, including `.previewFile.gif/.jpg/.png` thumbnails tied to specific files. `outputS3AssetPreviewPath` is reserved for asset-level preview images that represent the asset as a whole. Most pipelines producing per-file previews write to `outputS3AssetFilesPath`. The auxiliary path is used only for temporary files or special non-versioned data such as Potree octree viewer files.
:::

## Job Tags

Every job a VAMS-deployed pipeline starts carries two tags:

| Tag key          | Value                                                                                                                      |
| :--------------- | :------------------------------------------------------------------------------------------------------------------------- |
| `vams:stackname` | The deployment's core stack name (`<name>-core-<baseStackName>`), the same value the stack tags its own AWS resources with |
| `vams:pipeline`  | The pipeline that started the job, for example `preview3dThumbnail`, `zipArchive` or `isaacLabTraining`                    |

-   **AWS Batch jobs** get both tags when they are submitted, whether a pipeline's AWS Step Functions state machine or one of its Lambda functions submits them. The role that submits holds `batch:TagResource` for this, limited to these two tags with its own pipeline's values.
-   **Amazon ECS tasks** (RapidPipeline and ModelOps) take both tags from their task definition, which the RunTask state propagates to each task it starts.
-   **Kubernetes Jobs** (RapidPipeline on Amazon EKS) and their pods carry the label `vams/pipeline` with the pipeline value. Kubernetes label keys cannot contain `:`. Each deployment has its own cluster, so no stack label is needed.

These tags are for permissions, not cost reporting. Today every pipeline role that can end an AWS Batch job may end any job in the account and Region. A later release limits each role's `batch:TerminateJob` (and `ecs:StopTask`) to jobs whose `vams:stackname` and `vams:pipeline` tags match its own deployment and pipeline, using the `aws:ResourceTag` condition key. Nothing is limited yet, so no existing job or permission stops working.

-   Keep these tag keys off resources you manage yourself, and do not remove them from VAMS jobs.
-   A custom pipeline you deploy yourself is not affected by the later change. It may use the same tags if you want its roles scoped the same way.
-   Tag keys must not start with `aws:`, which AWS reserves. The `vams:` prefix is not reserved.
-   Tagging an Amazon ECS task requires the account's long task ARN format (the `taskLongArnFormat` account setting).

## Custom Pipelines

In addition to the built-in pipelines, you can register custom pipelines through the VAMS API or web interface. Custom pipelines can use any of the four execution types (Lambda, SQS, EventBridge, Deadline Cloud) and can target any compute resource accessible from your AWS account.

For detailed guidance on creating custom pipelines, see [Custom Pipelines](custom-pipelines.md).
