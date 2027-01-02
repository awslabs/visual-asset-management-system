# Gaussian Splatting Pipeline

The Gaussian Splatting pipeline generates 3D Gaussian splat reconstructions from images or video using the open-source 3D Reconstruction Toolbox. It accepts collections of photographs (as a ZIP archive) or video files and produces 3D Gaussian splat models viewable in the VAMS web interface. This pipeline runs on AWS Batch with GPU instances to accelerate the computationally intensive training process.

## Supported Input Formats

| Format      | Extension | Description                                                      |
| :---------- | :-------- | :--------------------------------------------------------------- |
| ZIP archive | `.zip`    | Archive containing a set of images for multi-view reconstruction |
| MP4 video   | `.mp4`    | Video file from which frames are extracted for reconstruction    |
| MOV video   | `.mov`    | QuickTime video file from which frames are extracted             |

## Output Formats

| Format | Extension | Description                                        |
| :----- | :-------- | :------------------------------------------------- |
| PLY    | `.ply`    | Standard 3D Gaussian splat point cloud for viewing |
| SOG    | `.sog`    | Compressed splat format for the PlayCanvas viewers |
| SPZ    | `.spz`    | Compressed splat format optimized for web viewing  |

### Camera file

Each run also writes a camera file for each `.ply`, `.sog` and `.spz` file it outputs. It holds the training camera poses, which the PlayCanvas Gaussian Splat Viewer uses to open at a capture camera (see [Gaussian splat orientation and starting camera](../concepts/viewers.md#gaussian-splat-orientation-and-starting-camera)).

The camera file is not an asset file. The container writes it as the splat file's viewer data in the auxiliary bucket, at `{databaseId}/{file key}/preview/cameras.json`: the per-file `preview` folder in which the Potree pipeline writes a point cloud's octree. `{file key}` is the key at which the workflow's output step stores the splat file in the asset: the asset's location, then the file's path with the run's output path extension (by default `/{executionId}/`) before its name. A pipeline record that sets a viewer subfolder (`auxPreviewPipelineSuffix`, none by default) moves the file into that subfolder, `preview/{subfolder}/cameras.json`, where the viewer does not look. The camera file therefore does not appear in the asset's file list, versions or search, and does not start a workflow trigger. Moving or copying the splat file moves or copies its viewer data with it; permanently deleting the file, or reverting it to another version, deletes its viewer data, camera file included. Clients read it through the auxiliary preview stream (`GET /database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{file key}/preview/cameras.json`, see [Stream Auxiliary Preview Asset](../api/files.md#stream-auxiliary-preview-asset)).

| Field         | Description                                                                                                                                                                            |
| :------------ | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema`      | `vams.splat.cameras`                                                                                                                                                                   |
| `version`     | `1`                                                                                                                                                                                    |
| `frame`       | `model`: positions and directions are in the trained model's frame                                                                                                                     |
| `up`          | Mean camera up direction in that frame                                                                                                                                                 |
| `nearPlane`   | Near plane the model was trained with, in model units (0.01 for Splatfacto)                                                                                                            |
| `files`       | The extension of the file the camera file describes (`.ply`, `.sog` or `.spz`) with a 3x3 `matrix` that maps the model frame onto the coordinates stored in that file                  |
| `initialView` | `camera`, the index of the training image in which COLMAP triangulated the most points, weighted by their median depth, and `target`, the point at that depth along its view direction |
| `cameras`     | One entry per training image: `image`, `position`, `forward`, `up`, and `fovY` (vertical field of view, degrees) and `aspect` when the run recorded the intrinsics                     |
| `output`      | The asset the run writes the file into (`databaseId`, `assetId`) and the run's workflow `executionId`                                                                                  |

The pipeline measures each `matrix` by matching the file's gaussians against the trained model's, so it holds whichever export rotation settings the run used. The file is written for runs trained with nerfstudio (Splatfacto), which records the transform from the reconstruction to the model frame in `dataparser_transforms.json`. A run without that transform, or a file whose gaussians do not match the model, has no camera file, and the viewer frames the splat's bounding box instead. A failure to write the camera file is logged and does not fail the run.

The container writes the camera file before the workflow's output step decides whether to store each splat file in the asset. An output the step does not store, for example one at a path that an asset nested in the output asset holds, or any output of a run that stops before that step, still leaves its camera file at that path. The viewer therefore uses a camera file only for a file of the asset that `output` names whose viewed version the `output` execution wrote: the file's version history names the execution that wrote each version. A primary-type change keeps the camera, because the version it writes has the same content as the version it was made from. A move, copy, rename or unarchive writes a version that no workflow execution wrote, and the viewer frames that file's bounding box.

## Architecture

```mermaid
flowchart LR
    subgraph Workflow["AWS Step Functions Workflow"]
        VE[vamsExecute Lambda]
        CP[constructPipeline Lambda]
        PE[pipelineEnd Lambda]
    end

    subgraph Batch["AWS Batch - GPU"]
        Input[Input Processing<br/>Extract Images]
        SfM[Structure from Motion<br/>COLMAP / GLOMAP]
        Train[Gaussian Splatting<br/>NerfStudio splatfacto]
        Export[Export PLY / SPZ]
    end

    S3In[(Asset Bucket<br/>Input Files)]
    S3Out[(Asset Bucket<br/>Output Splats)]
    Aux[(Auxiliary Bucket<br/>Temporary Files)]

    VE --> CP
    CP --> Input
    S3In --> Input
    Input --> SfM
    SfM --> Train
    Train --> Export
    Export --> S3Out
    Input -.->|temp files| Aux
    SfM -.->|temp files| Aux
    Export --> PE
```

### Processing Steps

The pipeline executes four major stages within a single AWS Batch GPU job:

1. **Input Processing** -- Accepts a ZIP archive of images or a video file. Videos are decomposed into individual frames. Input format and quality are validated.

2. **Structure from Motion (SfM)** -- Uses COLMAP or GLOMAP for camera pose estimation. This stage generates a sparse 3D point cloud and estimates camera intrinsic and extrinsic parameters from the input images.

3. **3D Gaussian Splatting** -- Uses NerfStudio's splatfacto implementation to train a 3D Gaussian representation of the scene. GPU acceleration is used for the iterative training process.

4. **Output Generation** -- The trained model is exported as a PLY file for standard 3D viewing and optionally as a compressed SPZ format for optimized web viewing. Results are uploaded to the asset bucket in Amazon S3.

### Duplicate Job Detection

The `constructPipeline` Lambda function includes a deduplication mechanism that uses lock files in the auxiliary Amazon S3 bucket. If the same job name and input file combination is submitted within a 5-minute window, the duplicate request is rejected. This prevents redundant GPU workloads from accidental double-triggers.

## Configuration

Enable this pipeline in `infra/config/config.json`:

```json
{
    "app": {
        "useGlobalVpc": {
            "enabled": true
        },
        "pipelines": {
            "useSplatToolbox": {
                "enabled": true,
                "useCodeBuild": true,
                "autoRegisterWithVAMS": true
            }
        }
    }
}
```

### Configuration Options

| Option                 | Default | Description                                                                                               |
| :--------------------- | :------ | :-------------------------------------------------------------------------------------------------------- |
| `enabled`              | `false` | Deploy the Gaussian Splatting pipeline infrastructure. Requires the global VPC.                           |
| `useCodeBuild`         | `false` | Build the container image with AWS CodeBuild instead of locally during `cdk deploy`. See Container Image. |
| `autoRegisterWithVAMS` | `false` | Automatically register the pipeline and workflow during CDK deployment.                                   |

:::note[No Auto-Trigger on Upload]
Unlike preview pipelines, the Gaussian Splatting pipeline does not support `autoRegisterAutoTriggerOnFileUpload`. Reconstruction jobs are resource-intensive and should be triggered intentionally through the VAMS web interface or API.
:::

## Pipeline Parameters

Parameters are supplied through the selected configuration template's `configBody` (or a per-run
override). Only keys the container recognizes take effect; an unrecognized key is skipped and reported
on the container's own log line.

Five of them are declared as template tags, so the execute form renders a field for each and the value
is substituted into the body at launch. The **Template tag** column names that field's tag key; a row
with `--` is not tag-backed and is set by editing the configuration body.

| Parameter                  | Template tag         | Description                                                                                          | Default                                                                |
| :------------------------- | :------------------- | :--------------------------------------------------------------------------------------------------- | :--------------------------------------------------------------------- |
| `MODEL`                    | --                   | Splatting model type (for example `splatfacto-mcmc`, `splatfacto`, `splatfacto-big`)                 | `splatfacto-mcmc` in both templates; `splatfacto` when a body omits it |
| `NUM_GAUSSIANS`            | `NUM_GAUSSIANS`      | Most Gaussians `splatfacto-mcmc` keeps while training; bounds GPU memory ([GPU memory](#gpu-memory)) | `3000000` in both templates; `1000000` when a body omits it            |
| `MAX_STEPS`                | --                   | Number of training iterations                                                                        | `15000`                                                                |
| `RECON_SOFTWARE_NAME`      | --                   | Reconstruction software (`colmap`, `glomap`, `hloc`, `map_anything`)                                 | `glomap`                                                               |
| `SPHERICAL_CAMERA`         | --                   | Treat the input as a 360/spherical capture                                                           | `False`                                                                |
| `REMOVE_BACKGROUND`        | --                   | Enable background removal from input images                                                          | `False`                                                                |
| `ENABLE_SPZ`               | --                   | Export the compressed SPZ splat format                                                               | `True`                                                                 |
| `ENABLE_SOG`               | --                   | Export the SOG splat format                                                                          | `True`                                                                 |
| `RUN_RECON`                | `RUN_RECON`          | Recover camera poses from the input capture before training                                          | `True`                                                                 |
| `RUN_TRAIN`                | `RUN_TRAIN`          | Train the splat model                                                                                | `True`                                                                 |
| `CROP_OUTPUT_BOUNDS`       | `CROP_OUTPUT_BOUNDS` | Trim the exported splat to the reconstructed scene bounds                                            | `False`                                                                |
| `CROP_MODE`                | `CROP_MODE`          | How the crop bounds are computed (`rigid_body`, `environment`)                                       | Set per template                                                       |
| `BACKGROUND_REMOVAL_MODEL` | --                   | Segmentation model used for background and human-subject removal                                     | `u2net`                                                                |
| `REMOVE_OBJECT`            | --                   | Remove the objects named by `OBJECT_REMOVAL_OBJECTS` from the input                                  | `False`                                                                |
| `OBJECT_REMOVAL_ACTION`    | --                   | `remove` masks the object out; `erase` inpaints it with SDXL                                         | `erase`                                                                |
| `OBJECT_REMOVAL_OBJECTS`   | --                   | Objects the object-removal step targets                                                              | `['human']`                                                            |

Clearing `RUN_RECON` reuses camera poses from an earlier run, and clearing `RUN_TRAIN` exports from an
already-trained model. Both read that run's archive from the input, so neither applies to a fresh
capture.

A run with both cleared only exports, and it needs `FILTER_BLURRY_IMAGES` set to `False` in the
configuration body. With the blur filter on (its default) and neither pose prior
(`USE_POSE_PRIOR_TRANSFORM_JSON`, `USE_POSE_PRIOR_COLMAP_MODEL_FILES`) on, a run with both cleared fails
before the job starts any processing, with a message that names the three settings.

### Template configuration body

The **Objects (standard capture)** template's body. Each placeholder is resolved from its form field at
launch. A boolean tag renders a JSON `true` or `false` and an integer tag a JSON number, so their
placeholders carry no quotes, while `CROP_MODE` renders text and sits inside the string it fills:

```json
{
    "MODEL": "splatfacto-mcmc",
    "NUM_GAUSSIANS": {{NUM_GAUSSIANS}},
    "RUN_RECON": {{RUN_RECON}},
    "RUN_TRAIN": {{RUN_TRAIN}},
    "CROP_OUTPUT_BOUNDS": {{CROP_OUTPUT_BOUNDS}},
    "CROP_MODE": "{{CROP_MODE}}"
}
```

:::note
The pipeline ships two templates — **Objects (standard capture)** for standard object captures, and
**Environments (360 / spherical capture)**, which additionally sets `SPHERICAL_CAMERA`. Both declare
the same five template tags and differ in the `CROP_MODE` default: `rigid_body` for Objects, which
fits a tight box around a single object, and `environment` for Environments, which keeps the
surrounding scene. Both also allow a per-run configuration edit, so any parameter above can be set on
the execute form, tag-backed or not.
:::

### GPU memory

The GPU memory a training run needs grows with the number of Gaussians the model holds, and the
pipeline's instances (`g5.4xlarge`, `g5.8xlarge`, `g6.4xlarge`, `g6.8xlarge`) each carry one 24 GB
GPU. The `splatfacto` model adds Gaussians until its last densification step without a bound: a
165-photo capture of 18 MP photos, trained at the 3840 x 2880 resolution cap, reached 8.3 million
Gaussians at step 14,000 of 15,000 and ran out of GPU memory after about 70 minutes of training. Both
templates therefore train `splatfacto-mcmc`, which keeps at most `NUM_GAUSSIANS` Gaussians (3,000,000
by default).

-   **Out of GPU memory.** The execution fails with `The GPU ran out of memory`, naming the exit status,
    the model and the cap the run used. Camera reconstruction, background removal and object erasure
    also run on the GPU, so the message does not name a stage. Lower **Maximum number of Gaussians** on
    the execute form, use fewer or smaller photos, or run on a GPU with more memory.
-   **More detail.** On a GPU with more memory, raise **Maximum number of Gaussians**.
-   **Another model.** Set `MODEL` in the configuration body. `NUM_GAUSSIANS` caps only
    `splatfacto-mcmc`. To resume training or export from an earlier run's archive, set `MODEL` to the
    model that archive was trained with.

When a run reconstructs camera poses, the input images are first scaled down to at most 3840 pixels on
the long side (`AUTOSCALE_DATASET`, on by default), and further when the toolbox estimates that the
image set does not fit the GPU. A `NUM_GAUSSIANS` value that is not a positive whole number fails the
execution before camera reconstruction starts.

## Prerequisites

### GPU Instance Availability

This pipeline requires GPU-enabled instances for AWS Batch compute. The CDK stack creates a GPU compute environment using the `BatchGpuPipelineConstruct`, and its AWS Batch job definition sets:

| Resource    | Value                                  |
| :---------- | :------------------------------------- |
| vCPUs       | 16                                     |
| Memory      | 60,000 MiB (about 58.6 GiB)            |
| GPU         | 1 (NVIDIA)                             |
| Attempts    | 1 (a failed job is not retried)        |
| Job timeout | 259,200 seconds (72 hours) per attempt |

The compute environment launches `g5.4xlarge`, `g5.8xlarge`, `g6.4xlarge` or `g6.8xlarge`, without the types the deployment Region does not offer, because AWS Batch sets a compute environment that lists such a type to `INVALID` at the first job. In `eu-west-1`, which offers no G6, it lists the two G5 types; AWS GovCloud (US) and the AWS European Sovereign Cloud offer no G5, so there it lists `g6.4xlarge` and `g6.8xlarge` alone. `cdk synth` warns about each type it leaves out, and stops with an error in a Region that offers none of them (`us-west-1`, `ap-northeast-3` and `ap-southeast-1`).

:::warning[GPU Instance Limits]
Ensure your AWS account has sufficient GPU instance quotas for the target region. Common GPU instance types used include G4dn, G5, and P3 families. If the compute environment cannot provision instances, jobs will remain in a RUNNABLE state indefinitely.
:::

### VPC with Internet Access

The pipeline runs on AWS Batch with GPU instances in **private subnets** that have internet access via a NAT Gateway. Internet access is required during the container build process to download model weights and dependencies. Most of those weights ship inside the image, so a job needs no egress for background removal or for `OBJECT_REMOVAL_ACTION=remove`. The default `OBJECT_REMOVAL_ACTION=erase` is the exception: it fetches Stable Diffusion XL at run time, as do the opt-in `dn-splatter` model variants (LPIPS and ZoeDepth), so those need egress from the job's subnets. This pipeline requires the global VPC: set `app.useGlobalVpc.enabled` to `true` alongside `useSplatToolbox`, or configuration validation fails with an error naming the pipeline.

### Container Image

The container image is automatically synced from the upstream open-source repository during CDK deployment:

-   **Repository**: [Open Source 3D Reconstruction Toolbox for Gaussian Splats](https://github.com/aws-solutions-library-samples/guidance-for-open-source-3d-reconstruction-toolbox-for-gaussian-splats-on-aws)
-   **Pinned commit**: The CDK stack pins the upstream repository to a specific commit hash, so every deployment builds from the same upstream sources.
-   **Integration**: A VAMS-specific entry point (`__main__.py`, with its `vams_utils` package) wraps the upstream pipeline with Amazon S3 I/O and AWS Step Functions callback handling.

The sync process clones the upstream repository at the pinned commit and copies the container files into the pipeline directory. The synth verifies that the checked-out commit matches the pinned hash and that the VAMS entry point is staged into the Dockerfile, and fails the deployment if either check does not hold rather than building from stale sources.

:::note[The pin covers the upstream commit, not every source the image build fetches]
The upstream Dockerfile fetches further third-party sources while the image builds. Most are pinned — cloned and then reset to a recorded commit, or fetched at a version tag — and the rest resolve to whatever the source serves at build time, so two builds of the same pinned commit can produce different images. That set is recorded by URL in `dockerfilePinAudit.ts`, and the sync compares the synced Dockerfile against the record and fails the deployment's synthesis when it changes in either direction: a source that is newly unpinned, or a recorded one the upstream project has since pinned. The comparison runs only for a deployment that creates this pipeline. Before the comparison, the sync rewrites the Dockerfile so the image build fetches AttentiveEraser from its current repository, `Alibaba-VELLDEPTH/AttentiveEraser`, at a recorded commit, for its clone and for the two pipeline files it downloads.
:::

Set `useCodeBuild` to `true` to build the image with AWS CodeBuild instead of locally. The deployment then creates an Amazon ECR repository, uploads the container directory as an Amazon S3 source asset, and runs a CodeBuild project (Docker layer caching, privileged mode, in the pipeline VPC) that pushes the image to Amazon ECR; the AWS Batch job definition consumes that image. This avoids building the large CUDA image on the machine running `cdk deploy`. The build is started by a custom resource and continues after the deployment completes, so check its status before running the pipeline:

```bash
aws codebuild list-builds-for-project --project-name <SplatToolboxCodeBuild project>
```

Left at `false`, the image is built locally during `cdk deploy`.

#### Image build

The sync makes two changes to the upstream Dockerfile's build settings, and fails the synthesis when the Dockerfile no longer has the lines they change:

-   **GPU architectures.** The image compiles its CUDA code for the GPUs the compute environment launches only: compute capability 8.6 (G5, NVIDIA A10G) and 8.9 (G6, NVIDIA L4). Its CUDA code does not run on other GPU families.
-   **Compile jobs.** Every compile step runs at most `VAMS_BUILD_JOBS` parallel jobs. The CodeBuild build sets it to one job per 6 GiB of the build's memory (`VAMS_BUILD_GIB_PER_JOB` in the buildspec), at most one per vCPU and at least one, and prints the count, the memory and the vCPUs in its log (`Compile jobs ...`). The count follows the host CodeBuild gives the build, not the compute type alone. A local Docker build passes no value and uses 4 jobs. The bound is declared just before the first compile step, so a build with another job count than the cached image's rebuilds the compile steps and reuses the layers above them.

The CodeBuild project runs on `BUILD_GENERAL1_XLARGE` and allows a build 8 hours. That host builds the image faster and with more memory headroom than `BUILD_GENERAL1_LARGE`, which also builds it, with 2 compile jobs. A build with no Docker layer cache compiles every CUDA extension of the image. To trade build time against memory, override `VAMS_BUILD_GIB_PER_JOB` when you start a build:

```bash
aws codebuild start-build --project-name <SplatToolboxCodeBuild project> \
    --environment-variables-override name=VAMS_BUILD_GIB_PER_JOB,value=8,type=PLAINTEXT
```

A build started by hand pushes the content-addressed tag the deployment set, so the job definition uses its image.

## Infrastructure Components

| Resource                     | Service            | Purpose                                                                           |
| :--------------------------- | :----------------- | :-------------------------------------------------------------------------------- |
| GPU Compute Environment      | AWS Batch          | GPU-accelerated container execution                                               |
| Job Queue                    | AWS Batch          | Job scheduling with GPU instance selection                                        |
| Job Definition               | AWS Batch          | Container configuration with GPU, memory, and storage settings                    |
| Container Image              | Amazon ECR         | 3D reconstruction toolbox container                                               |
| Step Functions State Machine | AWS Step Functions | Workflow orchestration                                                            |
| Lambda Functions (4)         | AWS Lambda         | Pipeline coordination (vamsExecute, openPipeline, constructPipeline, pipelineEnd) |

## How It Works

1. A user uploads images (ZIP) or video (MP4/MOV) to VAMS and triggers the Gaussian Splatting workflow.
2. The `vamsExecute` Lambda function receives the workflow event and forwards it with all S3 output paths, and the output asset's database, location and output path extension with the auxiliary bucket from the run's manifest, to the `constructPipeline` Lambda function.
3. The `constructPipeline` Lambda function checks for duplicate jobs, then builds a `SPLAT` stage definition directing output to `outputS3AssetFilesPath` (asset bucket), temporary files to `inputOutputS3AssetAuxiliaryFilesPath` (auxiliary bucket), and each output's viewer data to its `outputViewerData` location.
4. AWS Batch submits a GPU job. The container downloads the input, runs the full reconstruction pipeline (SfM + Gaussian Splatting + export), uploads the resulting PLY/SOG/SPZ files to Amazon S3, and writes the camera file of each splat file into that file's viewer data in the auxiliary bucket.
5. AWS Step Functions receives the task token callback, and the `pipelineEnd` Lambda function finalizes the execution. The process-output step registers the generated 3D files in VAMS.
6. Users can view the generated Gaussian splat in the VAMS web interface using the built-in splat viewer plugin.

## Attribution

The container image ships the segmentation model weights the optional background-removal and object-removal steps load: the U^2-Net weights (Apache-2.0) as redistributed by [backgroundremover](https://github.com/nadermx/backgroundremover) (MIT), their ONNX forms and [BiRefNet](https://github.com/ZhengPeng7/BiRefNet) portrait matting (MIT) resolved through [rembg](https://github.com/danielgatis/rembg) (MIT), the SAM 2.1 hiera-large checkpoint ([SAM 2](https://github.com/facebookresearch/sam2), Apache-2.0), and four torchvision checkpoints (BSD-3-Clause). Stable Diffusion XL, used by the default object-erase action, is fetched at run time rather than shipped. See [Notices](../additional/notices.md) for the full list.

## Related Resources

-   [Pipeline System Overview](overview.md)
-   [3D Preview Thumbnail Pipeline](3d-thumbnail.md) -- generates preview images from 3D files including Gaussian splat outputs
    ![Pipeline Architecture](/img/pipeline_usecase_splatToolbox.png)
