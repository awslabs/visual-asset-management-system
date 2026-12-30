# NVIDIA FoundationFlow Scene Flow Pipeline

The NVIDIA FoundationFlow pipeline estimates dense, metric 3D scene flow between two RGB-D frames: for every pixel of the first frame, how far and in which direction that point of the scene moved in metres before the second frame. It writes the flow arrays, a visualization image and a point cloud coloured by motion beside the input file in the asset.

:::danger[Non-commercial licence: read before you enable it]
FoundationFlow code and weights are licensed under the [NVIDIA License](https://huggingface.co/nvidia/FoundationFlow) for **non-commercial research or evaluation use only**. The checkpoint also carries Meta's DINOv3 backbone weights under the [DINOv3 License](https://github.com/facebookresearch/dinov3/blob/main/LICENSE.md), whose trade-control terms bar use that is subject to the International Traffic in Arms Regulations (ITAR) and military, warfare, nuclear, espionage or weapons end uses.

VAMS distributes neither the code nor the weights. The container image clones the upstream code at a pinned commit when it is built in your account, and the job downloads the checkpoint from Hugging Face with your token at run time. The pipeline deploys only when you set `acceptNvidiaNonCommercialLicense` to `true`, which records that you have read both licences and that your deployment's use complies with them.
:::

:::info[An NVIDIA Isaac model, not a Cosmos model]
FoundationFlow is an NVIDIA Isaac research model. It has its own configuration block, `app.pipelines.useNvidiaFoundationFlow`, and its own nested stack with its own Hugging Face token, container build, model cache, AWS Batch compute environment, job queue and state machine. It needs no NVIDIA Cosmos setting, and it deploys with or without the Cosmos pipelines.
:::

## Overview

| Property                     | Value                                                                                                            |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| **Model**                    | `nvidia/FoundationFlow` (DINOv3 ViT-L/16 frozen backbone, about 300M parameters, plus a 13.9M-parameter decoder) |
| **Pipeline and workflow ID** | `nvidia-foundationflow-v1`                                                                                       |
| **Configuration flag**       | `app.pipelines.useNvidiaFoundationFlow.enabled`                                                                  |
| **Execution type**           | Lambda (asynchronous with callback), running an AWS Batch GPU job                                                |
| **Category**                 | WFM                                                                                                              |
| **Input**                    | One `.zip` frame-pair bundle, one `.zip` sequence bundle, or five selected pair files                            |
| **Output**                   | `.sceneflow.npz`, `.sceneflow.png` and `.sceneflow.ply` beside the input; `.sceneflow.mp4` for a sequence        |
| **GPU**                      | 1 NVIDIA Ampere, Ada Lovelace or Hopper GPU, 4 vCPUs and 16 GiB of memory per job                                |
| **Timeout**                  | 8 hours (AWS Batch job and VAMS workflow task), 9 hours (pipeline state machine)                                 |
| **Upload trigger**           | Off unless you set `autoTriggerOnFileExtensionsUpload`                                                           |

## Architecture

```mermaid
graph LR
    subgraph "Container Build"
        S3[S3 Container Source] --> CB[CodeBuild - Optional]
        CB --> ECR[ECR Repository]
    end
    subgraph "Pipeline Execution"
        API[VAMS API] --> WF[Workflow SFN]
        WF --> VE[vamsExecute Lambda]
        VE --> OP[openPipeline Lambda]
        OP --> SFN[Pipeline SFN]
        SFN --> CP[constructPipeline Lambda]
        CP --> BATCH[AWS Batch GPU Job]
        BATCH --> ECR
        BATCH --> EFS[EFS Model Cache]
        BATCH --> S3M[S3 Model Cache]
        SFN --> PE[pipelineEnd Lambda]
    end
```

### Processing Stages

1. **Input check (no GPU)** -- The openPipeline Lambda function reads the `.zip` bundle's directory with ranged reads, without downloading or extracting it, and refuses a bundle that breaks the rules in [What is checked](#what-is-checked) before any GPU instance starts.
2. **Checkpoint** -- The job uses the checkpoint from the Amazon EFS cache when its SHA-256 matches the value pinned in the container, restores it from the Amazon S3 model cache otherwise, and downloads it from Hugging Face only when neither copy exists. A cached copy that fails the check is downloaded again.
3. **Inference (AWS Batch on one GPU)** -- The container decodes and checks the frames, runs FoundationFlow, and writes the outputs. When the GPU's correlation kernel does not load, the job uses the slower PyTorch implementation and records it.
4. **Output processing** -- VAMS registers the outputs as files of the asset, with the run's settings as file attributes.

## Prerequisites

:::warning[Hugging Face licence gate]
`nvidia/FoundationFlow` is a gated repository. The Hugging Face account that owns the token must open the [model page](https://huggingface.co/nvidia/FoundationFlow), accept the licence and be granted access. Without it, every job fails at the checkpoint download with a 401 or 403 error.
:::

-   **Hugging Face token** -- A Read access token of the account that accepted the licence. Store it in AWS Secrets Manager as a plain-text secret in the deployment Region and set `huggingFaceTokenSecretArn` in the `useNvidiaFoundationFlow` block to the secret's complete ARN. For a test deployment you can set `huggingFaceToken` instead; the [Cosmos Reason prerequisites](nvidia-cosmos-reason.md#prerequisites) describe what that form exposes.
-   **GPU capacity** -- The deployment Region must offer at least one of the configured instance types. See [GPU recommendations](#gpu-recommendations).
-   **Network** -- `app.useGlobalVpc.enabled` must be `true`. The jobs run in the private pipeline subnets and reach Hugging Face over HTTPS through the VPC's NAT gateway. Their security group allows outbound TCP 443 and NFS (TCP 2049) to the pipeline's model cache file system only.

## Configuration

Set the `useNvidiaFoundationFlow` block under `app.pipelines` in `config.json`:

```json
{
    "app": {
        "useGlobalVpc": { "enabled": true },
        "pipelines": {
            "useNvidiaFoundationFlow": {
                "enabled": true,
                "acceptNvidiaNonCommercialLicense": true,
                "huggingFaceToken": "",
                "huggingFaceTokenSecretArn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:team/hf-token-AbC123",
                "useCodeBuild": true,
                "autoRegisterWithVAMS": true,
                "autoTriggerOnFileExtensionsUpload": "",
                "instanceTypes": ["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"],
                "maxVCpus": 32
            }
        }
    }
}
```

| Option                              | Default                                      | Description                                                                                                                                                                                                                                                                             |
| ----------------------------------- | -------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `enabled`                           | `false`                                      | Deploys the FoundationFlow nested stack. Needs `app.useGlobalVpc.enabled` and a Hugging Face token.                                                                                                                                                                                     |
| `acceptNvidiaNonCommercialLicense`  | `false`                                      | Must be `true` when `enabled` is `true`, or deployment stops with a configuration error. Setting it confirms that you have read the NVIDIA License and the DINOv3 License and that your use complies with both.                                                                         |
| `huggingFaceTokenSecretArn`         | `""`                                         | Recommended. The complete ARN of an existing Secrets Manager secret in the deployment Region that holds the token as plain text. Set this or `huggingFaceToken`, not both.                                                                                                              |
| `huggingFaceToken`                  | `""`                                         | For test deployments: the token value itself, stored in Secrets Manager at deploy through a Lambda function's code. Deployment prints a warning when it is set.                                                                                                                         |
| `useCodeBuild`                      | `false`                                      | Builds the image in AWS CodeBuild into an Amazon ECR repository VAMS owns instead of a local Docker build. The build starts during the deployment and finishes after it, so wait for the CodeBuild project in the stack outputs to report `SUCCEEDED` before the first run.             |
| `autoRegisterWithVAMS`              | `true`                                       | Registers the pipeline, the workflow and its three templates with VAMS at deploy time.                                                                                                                                                                                                  |
| `autoTriggerOnFileExtensionsUpload` | `""`                                         | Comma-separated extensions that start the workflow on upload. Empty means no upload trigger. Avoid `.zip` on a database that holds other archives: every upload of one would start a GPU job that then refuses the input.                                                               |
| `instanceTypes`                     | `["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"]` | EC2 GPU instance types for the AWS Batch compute environment (`BEST_FIT_PROGRESSIVE`). Each type needs at least one GPU of the Ampere, Ada Lovelace or Hopper family. The AWS GovCloud (US) and AWS European Sovereign Cloud templates and defaults use `["g6.2xlarge", "g6.4xlarge"]`. |
| `maxVCpus`                          | `32`                                         | Scales the compute environment: its maximum vCPUs is twice this value. Each job takes one GPU, so with the default one-GPU types the default of 64 vCPUs runs up to 8 jobs at once on `g6.2xlarge` (8 vCPUs each).                                                                      |

The compute environment always scales to zero between jobs; the block has no warm-instance option.

**Configuration validation** stops the deployment when the pipeline is enabled and:

-   `acceptNvidiaNonCommercialLicense` is not `true`;
-   neither or both of `huggingFaceToken` and `huggingFaceTokenSecretArn` are set;
-   `app.useGlobalVpc.enabled` is not `true`;
-   `instanceTypes` is empty, or holds an entry that is not a non-empty string;
-   `instanceTypes` names a `g4dn` (NVIDIA T4, Turing), `p3` or `p3dn` (NVIDIA V100, Volta) type, which FoundationFlow's correlation kernel does not support;
-   `instanceTypes` names a G5, G6, GR6 or G6e type too small for the pair job's 4 vCPUs and 16,384 MiB of memory. Too small: `g5.xlarge` and `g6.xlarge`, which register only about 15,860 MiB with Amazon ECS. `g6e.xlarge` is large enough;
-   `maxVCpus` is not a positive whole number;
-   `autoTriggerOnFileExtensionsUpload` is not a string.

It warns about a type whose GPU count it cannot verify, such as a type with no GPU, and, in AWS GovCloud (US) and the AWS European Sovereign Cloud, about the DINOv3 License's trade-control terms.

## Input forms

Choose the template that matches the input when you run the workflow. Every form needs two RGB frames of one size that share one camera matrix, with depth aligned to the RGB frames.

| Template                               | Select     | Contents                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| -------------------------------------- | ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `foundationflow-pair-bundle` (default) | one `.zip` | `rgb1` and `rgb2` (or `image1` and `image2`) as `.png`, `.jpg` or `.jpeg`; `depth1` and `depth2` as 16-bit single-channel `.png` or a 2-D `.npy` in metres; the camera matrix as `K.txt` or `intrinsics.txt` (nine numbers, row-major) or `intrinsics.json` (`fx`, `fy`, `cx`, `cy`). The files sit at the top level or inside one folder. An optional `sceneflow.json` names other file names for these roles and may set `depthPngUnitsPerMeter` and `depthScale`. |
| `foundationflow-sequence-bundle`       | one `.zip` | `rgb/NNNNNN.png` (or `.jpg`) and `depth/NNNNNN.png` (16-bit) or `.npy` with the same frame numbers, and `K.txt`, `intrinsics.txt` or `intrinsics.json` at the top level. Frames pair as (t, t + `PAIR_STRIDE`) in frame order, up to `MAX_PAIRS` pairs, and only the frames those pairs use are extracted.                                                                                                                                                           |
| `foundationflow-pair-files`            | five files | The five files of one pair, named for their role as in the pair bundle. The role comes from the file name, never from the order of selection. Outputs are named after the `rgb1` file.                                                                                                                                                                                                                                                                               |

### What is checked

The pipeline refuses an input before any GPU starts when a bundle breaks one of these rules:

| Rule                 | Pair bundle                                                                                    | Sequence bundle                                                 |
| -------------------- | ---------------------------------------------------------------------------------------------- | --------------------------------------------------------------- |
| Members              | At most 16                                                                                     | At most 1,068                                                   |
| Uncompressed size    | At most 2 GiB                                                                                  | At most 50 GiB                                                  |
| Member names         | Relative only: no `..`, absolute path, backslash, drive letter or control character            | Same                                                            |
| Links and encryption | None                                                                                           | None                                                            |
| Compression          | Stored or deflate only; a member of 16 MiB or more that expands more than 100 times is refused | Same                                                            |
| Roles                | Each role present once                                                                         | Matching `rgb` and `depth` frame numbers, and one camera matrix |

The container then refuses, and the execution ends `FAILED` with the reason, when:

-   the two frames differ in size, or a depth map's size differs from its frame;
-   a depth `.png` is 8-bit (depth must be 16-bit), or a `.npy` file needs pickle to load;
-   the camera matrix is not valid: `fx` and `fy` must be positive, the principal point inside the frame, the last row `0 0 1`, with no skew;
-   less than 1% of the first frame has valid depth;
-   a frame is larger than the GPU's memory fits and `DOWNSCALE_TO_FIT` is off.

A refused input writes nothing to the asset.

### Depth scale

FoundationFlow works in its own depth units. `DEPTH_SCALE` sets how many model units make one metre: `2.0` suits indoor, tabletop and room-scale scenes, and driving scenes need about `0.19`. A wrong value gives a degraded result without an error, so set it for the scene type. `DEPTH_PNG_UNITS_PER_METER` sets how 16-bit depth PNGs are read: `1000` for millimetre depth, as RealSense, ZED, Kinect and Isaac Sim exports write it. Float `.npy` depth is read in metres.

## Template options

| Option                      | Default   | Templates | Description                                                                                                                                                                                                                  |
| --------------------------- | --------- | --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DEPTH_SCALE`               | `2.0`     | all       | Model depth units per metre; greater than 0 and at most 100.                                                                                                                                                                 |
| `DEPTH_PNG_UNITS_PER_METER` | `1000`    | all       | 16-bit depth PNG units per metre.                                                                                                                                                                                            |
| `PRECISION`                 | `bf16`    | all       | `bf16` runs the network in bfloat16, which is faster and uses less GPU memory, with results within about 1% of `fp32`.                                                                                                       |
| `CAMERA_MOTION_FUSION`      | `true`    | all       | Runs FoundationFlow's training-free camera-motion fusion, which separates the camera's own motion from the scene's.                                                                                                          |
| `WRITE_POINT_CLOUD`         | `true`    | all       | Writes the `.sceneflow.ply` point cloud.                                                                                                                                                                                     |
| `POINT_CLOUD_MAX_POINTS`    | `2000000` | all       | Keeps every k-th point so the point cloud has at most this many (1 to 20,000,000).                                                                                                                                           |
| `DOWNSCALE_TO_FIT`          | `false`   | all       | When a frame is larger than the GPU's memory fits, resizes RGB with area filtering, depth with nearest neighbour and the camera matrix by the same factor, and records the factor. Off, such a frame fails before inference. |
| `PAIR_STRIDE`               | `1`       | sequence  | Pairs frame t with frame t + stride (1 to 30).                                                                                                                                                                               |
| `MAX_PAIRS`                 | `100`     | sequence  | Processes at most this many pairs, in frame order (1 to 500).                                                                                                                                                                |
| `WRITE_VIDEO`               | `true`    | sequence  | Writes the `.sceneflow.mp4` video of every pair's visualization.                                                                                                                                                             |

## Outputs

The outputs are written beside the input, in its folder of the asset, and named after it (`<name>` below):

| File                   | Contents                                                                                                                                                                                                                                               |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `<name>.sceneflow.npz` | NumPy arrays: `flow2d` (pixels), `inverse_depth_change` (1/m), `flow3d` (metres, in the frame-1 camera), `depth2` (metres), `intrinsics`, `valid_mask` and `depth_scale`.                                                                              |
| `<name>.sceneflow.png` | The two frames on top; the optical flow and the depth change below, blue toward the camera and red away from it.                                                                                                                                       |
| `<name>.sceneflow.ply` | Binary little-endian point cloud of the frame-1 points with valid depth, in metres in OpenCV camera axes (x right, y down, z forward), coloured by 3D motion direction and speed (grey below 5 mm), with `flow_dx`, `flow_dy` and `flow_dz` per point. |
| `<name>.sceneflow.mp4` | Sequence only: the visualization of every pair, in order. A sequence also writes `<name>/pair_NNNNNN.sceneflow.npz` per pair, and the first pair's `.png` and `.ply`.                                                                                  |

The `.png` and `.mp4` open in the VAMS file preview. The `.ply` opens in point cloud tools such as CloudCompare, MeshLab or Open3D. The `.npz` is for analysis in Python with NumPy.

Each output carries file attributes that record how it was made: `sceneflow_model`, `sceneflow_checkpoint_revision`, `sceneflow_upstream_commit`, `sceneflow_licence`, `sceneflow_depth_scale`, `sceneflow_depth_units`, `sceneflow_precision`, `sceneflow_correlation` (`cuda` or `pytorch`), `sceneflow_gpu`, `sceneflow_input_version_id`, `sceneflow_axes`, `sceneflow_resolution`, `sceneflow_downscale_factor`, `sceneflow_runtime_seconds`, `sceneflow_mean_flow2d_px`, `sceneflow_mean_flow3d_mm` and `sceneflow_valid_depth_fraction`, plus `sceneflow_point_count` on the point cloud and `sceneflow_pairs` or `sceneflow_pair` for a sequence. The execution's results also hold a `sceneflow-report.json` run report.

## GPU recommendations

Each job uses one GPU, 4 vCPUs and 16 GiB of memory. The upstream project publishes peak GPU memory in bf16 of 10.4 GiB at 1080p and 3.31 GiB at 1242 x 375. The container works out a pixel budget from the GPU it runs on and refuses, or with `DOWNSCALE_TO_FIT` resizes, a larger frame.

| Instance type | GPU              | GPU memory | Frame size it fits (approx.) |
| ------------- | ---------------- | ---------- | ---------------------------- |
| `g6.2xlarge`  | 1x L4 (Ada)      | 24 GB      | 4 megapixels                 |
| `g5.2xlarge`  | 1x A10G (Ampere) | 24 GB      | 4 megapixels                 |
| `g6e.xlarge`  | 1x L40S (Ada)    | 48 GB      | 9 megapixels                 |

T4 (`g4dn`) and V100 (`p3`, `p3dn`) instances are refused at deploy time.

## Model caching

The checkpoint, `foundationflow_v1.pth` (1,268,619,147 bytes) at revision `099f320679a3a64c8564d6ceaf056211493aadd2`, is cached on the pipeline's own Amazon EFS file system, under `/mnt/efs/foundationflow-models/hf_cache/foundationflow`, and backed up to the pipeline's Amazon S3 model cache bucket under the `foundationflow/hf_cache` prefix. The container pins the checkpoint's SHA-256 and loads only a file that matches it, whichever cache it comes from.

:::warning[The Amazon S3 model cache bucket is RETAINED]
The FoundationFlow model cache bucket uses a `RETAIN` removal policy, so the cached checkpoint survives `cdk destroy` and turning the pipeline off. See [AWS resources](../architecture/aws-resources.md#amazon-s3-buckets) and [Uninstall the solution](../deployment/uninstall.md#step-2-delete-s3-buckets).
:::

## Container build

The image is built in your account from `backendPipelines/genAi/nvidia/foundationflow/container/`. It has two stages on pinned NVIDIA CUDA 12.8 Ubuntu 24.04 base images: a build stage compiles FoundationFlow's correlation kernel for Ampere, Ada Lovelace and Hopper GPUs (`8.0;8.6;8.9;9.0+PTX`), and the runtime stage runs as a non-root user with the Python packages from the container's lock file. With `useCodeBuild: true` the build runs in AWS CodeBuild and its project name is in the `FoundationFlowCodeBuildProject` stack output; the [Cosmos Reason page](nvidia-cosmos-reason.md#codebuild-optional) shows how to check a build. Without it, `cdk deploy` builds the image with Docker on the deploying host.

## Partitions

| Partition                    | What to know                                                                                                                                                                                                                                                                                                                                |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AWS (commercial)             | Default instance types `g6.2xlarge`, `g5.2xlarge`, `g6e.xlarge`.                                                                                                                                                                                                                                                                            |
| AWS GovCloud (US)            | Default instance types `g6.2xlarge`, `g6.4xlarge` (neither Region offers G5 or G6e). Deployment warns about the DINOv3 License's trade-control terms: confirm that the workload is outside them before you run the pipeline.                                                                                                                |
| AWS European Sovereign Cloud | Default instance types `g6.2xlarge`, `g6.4xlarge` (G6 is the only GPU family offered). The same trade-control warning applies. The job downloads the checkpoint from Hugging Face; where that is not allowed, place the Hugging Face cache files under the `foundationflow/hf_cache` prefix of the model cache bucket before the first run. |

VAMS has not run FoundationFlow in AWS GovCloud (US) or the AWS European Sovereign Cloud. Evaluate it in a non-production deployment there first.

## Running it with VamsCLI

```bash
# A frame-pair bundle, with the default template
vamscli workflow execute --workflow-database-id GLOBAL -w nvidia-foundationflow-v1 \
    --input-file <databaseId>:<assetId>:/captures/pair.zip

# A sequence bundle, every second frame, with the sequence template
vamscli workflow execute --workflow-database-id GLOBAL -w nvidia-foundationflow-v1 \
    --input-file <databaseId>:<assetId>:/captures/sequence.zip \
    --pipeline-parameters '{"nvidia-foundationflow-v1": {"templateId": "foundationflow-sequence-bundle", "templateTags": [{"key": "PAIR_STRIDE", "value": "2"}]}}'

# Five pair files of one asset
vamscli workflow execute --workflow-database-id GLOBAL -w nvidia-foundationflow-v1 \
    --input-file <databaseId>:<assetId>:/pair/rgb1.png --input-file <databaseId>:<assetId>:/pair/rgb2.png \
    --input-file <databaseId>:<assetId>:/pair/depth1.png --input-file <databaseId>:<assetId>:/pair/depth2.png \
    --input-file <databaseId>:<assetId>:/pair/K.txt \
    --pipeline-parameters '{"nvidia-foundationflow-v1": {"templateId": "foundationflow-pair-files"}}'
```

The workflow is registered in the `GLOBAL` database when `autoRegisterWithVAMS` is on. Run `vamscli workflow execute --help` for the other options.

## Troubleshooting

### `Correlation: the CUDA kernel did not load`

This warning in the job log means the job ran on the PyTorch implementation of the correlation step, which gives the same result more slowly. The outputs' `sceneflow_correlation` attribute reads `pytorch`. Check that the instance type is in a supported GPU family, and rebuild the image if it was built without the kernel.

### A frame is larger than the GPU fits

The execution fails with a message that names the frame size and the pixel budget. Turn on `DOWNSCALE_TO_FIT` for the run, or list an instance type with more GPU memory, such as `g6e.xlarge`.

### Hugging Face 401 or 403

The token's account has not accepted the licence on the [model page](https://huggingface.co/nvidia/FoundationFlow), or the token cannot read gated repositories. Accept the licence with the account that owns the token, or replace the secret's value with a token of that account.

### The input is refused

The execution's error names the rule the input broke (see [What is checked](#what-is-checked)). Fix the bundle and run it again; nothing was written to the asset.

## Attribution

FoundationFlow is developed by NVIDIA ([github.com/nvidia-isaac/FoundationFlow](https://github.com/nvidia-isaac/FoundationFlow)); VAMS builds its image from upstream commit `62f8dfbddf5872aba05513385640edcb49d37aca`. Its code and weights are licensed under the NVIDIA License for non-commercial research or evaluation use only. The checkpoint includes Meta's DINOv3 weights, and the backbone code is licensed under the DINOv3 License. Code that FoundationFlow adapts from other projects keeps its BSD-3-Clause or MIT licence, listed in the upstream `THIRD_PARTY_NOTICES.md`. The runtime image installs the Ubuntu `ffmpeg` package to write the sequence video. See [Notices](../additional/notices.md).

## Related pages

-   [NVIDIA Cosmos Predict](nvidia-cosmos-predict.md)
-   [NVIDIA Cosmos Reason](nvidia-cosmos-reason.md)
-   [NVIDIA Cosmos Transfer](nvidia-cosmos-transfer.md)
-   [Pipeline overview](overview.md)
-   [Deployment configuration](../deployment/configuration-reference.md)
