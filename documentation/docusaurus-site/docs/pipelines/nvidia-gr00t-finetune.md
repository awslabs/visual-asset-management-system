# NVIDIA Gr00t Fine-Tuning Pipeline

The NVIDIA Gr00t fine-tuning pipeline enables fine-tuning of NVIDIA's GR00T-N1.5-3B foundation model for embodied AI and robotics applications. The pipeline runs on GPU-accelerated AWS Batch instances, downloads training data from VAMS assets, and produces model checkpoints that are stored back to the asset.

:::info[Gr00t Model]
VAMS supports the **GR00T-N1.5-3B** model from NVIDIA's Isaac GR00T project. This 3B-parameter model is designed for robot manipulation tasks and supports both LoRA and full fine-tuning on user-provided datasets in LeRobot v2.1 format.
:::

## Overview

| Property               | Value                                                                       |
| ---------------------- | --------------------------------------------------------------------------- |
| **Model**              | GR00T-N1.5-3B (embodied AI foundation model)                                |
| **Pipeline ID**        | `nvidia-gr00t-finetune-n1-5-3b`                                             |
| **Configuration flag** | `app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.enabled`          |
| **Execution type**     | Lambda (asynchronous with callback)                                         |
| **Pipeline scope**     | Asset-level (downloads entire asset, not individual files)                  |
| **Input**              | LeRobot v2.1 dataset in `dataset/` subfolder + optional `gr00t_config.json` |
| **Output**             | Model checkpoints in `gr00tOutput_N1.5-3B_trainingjob_{TIMESTAMP}_{JOBID}/` |
| **Timeout**            | 8 hours (AWS Batch job), 8 hours (VAMS workflow task token)                 |

### Approximate Run Times

| Phase                        | Duration (g6e.4xlarge, 1 GPU) | Notes                                                  |
| ---------------------------- | ----------------------------- | ------------------------------------------------------ |
| Cold start (instance launch) | 5-10 min                      | Skipped if `useWarmInstances` is enabled               |
| Container image pull         | 5-8 min                       | Cached after first pull on instance                    |
| Model sync (EFS cached)      | 1-5 min                       | First run: 10+ min for model download from HuggingFace |
| Dataset download from S3     | 1-10 min                      | Depends on dataset size                                |
| Training (6000 steps)        | 60-120 min                    | Varies with batch size, LoRA vs full, dataset size     |
| Checkpoint upload to S3      | 1-5 min                       | Depends on checkpoint size                             |
| **Total (cached, LoRA)**     | **~80-150 min**               | LoRA fine-tuning (`loraRank` above 0)                  |
| **Total (cached, full)**     | **~120-200 min**              | Full fine-tuning (all components)                      |

:::tip[GPU Selection]
The default fine-tune template does not use LoRA (`loraRank` 0): it trains the projector and the diffusion model (`tuneProjector`, `tuneDiffusionModel`) and needs a GPU with more than 24 GB of memory. Each AWS Batch job reserves one GPU. VAMS has run the default fine-tune on the 48 GB NVIDIA L40S of `g6e.4xlarge` at batch size 4. On the 24 GB NVIDIA A10G of `g5.12xlarge` it runs out of GPU memory at step 0, even at batch size 2. If a run on a 48 GB GPU runs out of memory, lower `batchSize`. Deployment configuration validation warns when `instanceTypes` names a type whose GPU has 24 GB or less (the `g4dn`, `g5`, `g6`, `gr6` and `p3` families).
:::

## Container Build Options

VAMS supports two methods for building the Gr00t container:

### CodeBuild (Recommended)

When `useCodeBuild: true`, containers are built in the cloud using AWS CodeBuild:

-   Container source code is uploaded to S3 during CDK deployment
-   CodeBuild builds the Docker image and pushes to ECR
-   Batch job definitions reference the ECR image
-   Automatic rebuilds when container source code changes
-   Runs in the same private VPC subnets as the pipeline Batch compute, with NAT Gateway egress for internet access

**Advantages:**

-   No local Docker build required (avoids large GPU image builds on developer machines)
-   Faster iteration with high-bandwidth cloud builds
-   Automatic rebuilds on source changes

**Troubleshooting CodeBuild failures:** CodeBuild runs asynchronously after CDK deployment completes. If a container build fails, the CDK deployment itself will succeed but the Batch pipeline will fail with a container image pull error. To check build status:

```bash
# Get the CodeBuild project name from stack outputs
aws cloudformation describe-stacks --stack-name <your-stack-name> --query "Stacks[0].Outputs[?contains(OutputKey,'Gr00tFinetuneCodeBuildProject')].OutputValue" --output text

# Check build status
aws codebuild list-builds-for-project --project-name <project-name>
aws codebuild batch-get-builds --ids <build-id>
```

:::warning[CodeBuild Internet Access]
CodeBuild runs in the same private VPC subnets used by the Gr00t pipeline Batch compute environments. These private subnets require a NAT Gateway for internet egress, which is automatically provisioned when the Gr00t pipeline is enabled.
:::

### DockerImageAsset (Legacy)

When `useCodeBuild: false`, containers are built locally during CDK deployment using Docker and pushed to a CDK-managed ECR repository. This requires significant local resources and bandwidth.

## Architecture

The pipeline runs asset-level fine-tuning jobs on GPU-enabled AWS Batch compute instances with model caching on Amazon EFS.

```mermaid
graph LR
    subgraph "Container Build (Optional)"
        S3S[S3 Container Source] --> CB[CodeBuild - Optional]
        CB --> ECR[ECR Repository]
    end
    subgraph "Pipeline Execution"
        API[VAMS API] --> WF[Workflow SFN]
        WF --> VE[vamsExecute Lambda]
        VE --> OP[openPipeline Lambda]
        OP --> SFN[Pipeline SFN]
        SFN --> CP[constructPipeline Lambda]
        CP --> BATCH[AWS Batch Job]
        BATCH --> ECR
        BATCH --> EFS[EFS Model Cache]
        BATCH --> S3M[S3 Model Cache]
        BATCH --> S3A[S3 Asset Bucket]
        SFN --> PE[pipelineEnd Lambda]
    end
```

### Processing Stages

1. **Model Download and Caching (First Run Only)** -- On the first pipeline execution, the container downloads the GR00T-N1.5-3B model from HuggingFace to Amazon EFS. Subsequent runs reuse the cached model from EFS with S3 backup.

2. **Asset Download** -- The container downloads all asset files from S3 to a local working directory, excluding any previous training output folders (`gr00tOutput_*`) and the files of assets stored inside the run's asset (see [Assets Stored Inside the Run Asset](#assets-stored-inside-the-run-asset)). Previous outputs are never deleted from S3 -- they are only excluded from the local download.

3. **Configuration Resolution** -- Training configuration resolves through a 3-tier priority system:

    - **Priority 1 (highest):** `gr00t_config.json` file in the asset root
    - **Priority 2:** The configuration body of the pipeline template the run uses
    - **Priority 3:** Asset metadata keys (e.g., `GROOT_MAX_STEPS`, `GROOT_LORA_RANK`)
    - **Default:** Built-in defaults for all parameters

    The template body takes precedence over asset metadata because it is what the operator supplies on the execute screen, while the metadata keys are a standing default saved on the asset. A field left blank in the template falls through to the metadata value. The `gr00t_config.json` file is merged last, inside the container, so it overrides both.

4. **Fine-Tuning (AWS Batch on GPU Instances)** -- The container loads the base model from Amazon EFS, resolves the user-provided dataset (in LeRobot v2.1 format) from the asset, and runs fine-tuning using the gr00t training framework. Reserves one GPU, with LoRA or full fine-tuning and configurable training hyperparameters.

5. **Output Upload** -- Training checkpoints are uploaded to the asset S3 bucket in a structured folder: `gr00tOutput_N1.5-3B_trainingjob_{TIMESTAMP}_{JOBID}/`. All intermediate checkpoints (e.g., `checkpoint-2000/`, `checkpoint-4000/`, `checkpoint-6000/`) are included.

6. **HF Cache Backup** -- After successful training, the HuggingFace model cache on EFS is backed up to S3 for persistence across container restarts.

## Quick Start

Follow these steps to test the pipeline with an example dataset.

:::info[Dataset Format]
The GR00T fine-tuning pipeline requires training data in **LeRobot v2.1 format**. This is an open format used by the [LeRobot](https://github.com/huggingface/lerobot) robotics framework, consisting of `meta/` (metadata JSON files), `data/` (Parquet episode files with state/action data), and `videos/` (MP4 video episodes per camera). You can use any dataset that follows this structure — the examples below are just starting points. See the [LeRobot documentation](https://huggingface.co/docs/lerobot) for details on the format specification.
:::

### 1. Download an example dataset

The [youliangtan/so101-table-cleanup](https://huggingface.co/datasets/youliangtan/so101-table-cleanup) dataset is an SO-100/SO-101 robot manipulation dataset in LeRobot v2 format. Download it using the HuggingFace CLI:

```bash
pip install huggingface-hub
huggingface-cli download \
    --repo-type dataset youliangtan/so101-table-cleanup \
    --local-dir ./so101-table-cleanup
```

The downloaded dataset (if git cloned) has this structure:

```
so101-table-cleanup/
  meta/
    info.json                        # Dataset metadata
    episodes.jsonl                   # Episode index
    episodes_stats.jsonl             # Episode statistics
    tasks.jsonl                      # Task descriptions
  data/
    chunk-000/
      episode_000000.parquet         # State/action tabular data
      episode_000001.parquet
      ...
  videos/
    chunk-000/
      observation.images.front/      # Front camera video episodes
        episode_000000.mp4
        ...
      observation.images.wrist/      # Wrist camera video episodes
        episode_000000.mp4
        ...
```

:::tip[Other example datasets]

-   [nvidia/PhysicalAI-Robotics-GR00T-X-Embodiment-Sim](https://huggingface.co/datasets/nvidia/PhysicalAI-Robotics-GR00T-X-Embodiment-Sim) -- NVIDIA's cross-embodiment simulation dataset (larger, 307k entries)
-   See the [NVIDIA Isaac-GR00T getting started guide](https://github.com/NVIDIA/Isaac-GR00T/blob/main/getting_started/finetune_new_embodiment.md) for additional dataset examples and the [SO-100/SO-101 fine-tuning tutorial](https://huggingface.co/blog/nvidia/gr00t-n1-5-so101-tuning) for a complete walkthrough
    :::

### 2. Organize the asset folder

Place the dataset contents (in LeRobot v2.1 format) inside a `dataset/` subfolder. Upload the `meta/`, `data/`, and `videos/` directories -- skip the `.git/` folder and `.gitattributes` file if git cloned.

```
(asset root)
  dataset/                           # Default datasetPath
    meta/
      info.json
      episodes.jsonl
      episodes_stats.jsonl
      tasks.jsonl
    data/
      chunk-000/
        episode_*.parquet
    videos/
      chunk-000/
        observation.images.front/
          episode_*.mp4
        observation.images.wrist/
          episode_*.mp4
```

:::note[Missing files are handled automatically]

-   **`modality.json`** -- When using the default `dataConfig` of `so100_dualcam`, the container automatically creates the required `meta/modality.json` file if it is missing. You do not need to create it manually for SO-100/SO-101 datasets.
-   **`stats.json`** -- Some HuggingFace datasets include `episodes_stats.jsonl` instead of `stats.json`. The training script computes statistics automatically during dataset loading if they are missing.
    :::

### 3. Upload to VAMS

1. Create a new asset in any VAMS database
2. Upload the `dataset/` folder and all its contents to the asset, preserving the folder structure. The `meta/`, `data/`, and `videos/` directories should be nested inside `dataset/` at the asset root.

### 4. Run the pipeline

1. Navigate to the asset in VAMS
2. Open the Pipelines/Workflows panel
3. Select **"NVIDIA Gr00t N1.5 3B Fine-Tuning"**
4. Select the `gr00t-finetune-default` template and run it unchanged -- no metadata or configuration overrides needed

The template's configuration body is already set up for the SO-100/SO-101 dual-camera dataset format:

| Parameter       | Default          | Description                                          |
| --------------- | ---------------- | ---------------------------------------------------- |
| `datasetPath`   | `dataset`        | Matches the folder name uploaded                     |
| `dataConfig`    | `so100_dualcam`  | Correct for SO-100/SO-101 with front + wrist cameras |
| `maxSteps`      | `6000`           | Full training run                                    |
| `embodimentTag` | `new_embodiment` | Correct for SO-100 (not in pre-training data)        |

### 5. Quick smoke test (faster)

For a faster smoke test, edit the template configuration body on the execute screen to override these values:

```json
{
    "maxSteps": "500",
    "saveSteps": "250",
    "batchSize": "16"
}
```

This completes in approximately 10-20 minutes of training time (plus instance startup).

### 6. Expected output

A new folder appears in the asset after successful completion:

```
gr00tOutput_N1.5-3B_trainingjob_20260412T143022_abc123/
  checkpoint-250/
  checkpoint-500/
```

### 7. Optional: test config override

Upload a `gr00t_config.json` file to the asset root to test the configuration priority system:

```json
{
    "maxSteps": 1000,
    "saveSteps": 500,
    "loraRank": 32,
    "loraAlpha": 64
}
```

This overrides pipeline defaults and enables LoRA fine-tuning with rank 32.

### Expected timelines

| Phase                               | First Run      | Subsequent Runs      |
| ----------------------------------- | -------------- | -------------------- |
| Instance launch                     | 5-10 min       | 5-10 min (0 if warm) |
| Container image pull                | 5-8 min        | Cached               |
| Model download (HuggingFace to EFS) | 10-15 min      | Cached on EFS        |
| Asset download from S3              | 1-5 min        | 1-5 min              |
| Training (500 steps smoke test)     | 10-20 min      | 10-20 min            |
| Checkpoint upload to S3             | 1-2 min        | 1-2 min              |
| **Total (smoke test)**              | **~35-60 min** | **~20-35 min**       |

:::warning[The Amazon S3 model cache bucket is RETAINED]
Enabling this pipeline creates an Amazon S3 model cache bucket in addition to the Amazon EFS file system.
It uses a `RETAIN` removal policy, so it and its contents **survive `cdk destroy`** and require a manual
delete — unlike the EFS file system, which is removed with the stack. Cached weights make it one of the
largest buckets in a deployment, and it occupies one of the account's Amazon S3 bucket slots (100 by
default) until deleted.

The bucket is auto-named, so a retained copy does **not** block a redeploy. See
[AWS resources](../architecture/aws-resources.md#amazon-s3-buckets) for the full inventory and
[Uninstall the solution](../deployment/uninstall.md#step-2-delete-s3-buckets) for the cleanup steps.
:::

## Prerequisites

:::warning[HuggingFace access and model license required]
You must accept the NVIDIA GR00T model license on HuggingFace before using this pipeline. The pipeline will fail to download the model if the license has not been accepted.
:::

:::warning[License Notice]
The `nvidia/GR00T-N1.5-3B` base model is licensed under the [NVIDIA License](https://huggingface.co/nvidia/GR00T-N1.5-3B/blob/main/LICENSE), not the NVIDIA Open Model License of the Cosmos Predict, Reason and Transfer models. Section 3.3 of the license limits the model and any derivative works of it, including the checkpoints this pipeline fine-tunes from it, to non-commercial use, which the license defines as research or evaluation purposes only. Section 3.1 allows the model to be redistributed only under the same license and with a complete copy of it. Refer to your legal team before enabling this pipeline. See the `NOTICE.md` file at the repository root for details.
:::

-   **HuggingFace Account** -- Create an account at [huggingface.co](https://huggingface.co/).
-   **Accept License** -- Visit the model page and accept the license terms:

    | Model                                                               | Purpose                    | License                                                                         | HuggingFace URL                                     |
    | ------------------------------------------------------------------- | -------------------------- | ------------------------------------------------------------------------------- | --------------------------------------------------- |
    | [nvidia/GR00T-N1.5-3B](https://huggingface.co/nvidia/GR00T-N1.5-3B) | Base model for fine-tuning | [NVIDIA License](https://huggingface.co/nvidia/GR00T-N1.5-3B/blob/main/LICENSE) | [Link](https://huggingface.co/nvidia/GR00T-N1.5-3B) |

-   **HuggingFace Token** -- Generate a Read access token from your HuggingFace account settings. Store it in AWS Secrets Manager yourself (a plain-text secret whose value is the token) and set `huggingFaceTokenSecretArn` to the secret's complete ARN. This is the recommended setup: VAMS creates no secret and writes nothing to yours, the token never enters the config file or the CDK assets bucket, and a token you rotate stays in place across deployments. The secret must be in the deployment Region; replicate it there to use a token held in another Region.
    For a test deployment you can put the token value in `huggingFaceToken` instead (set exactly one of the two). VAMS then creates the secret and fills it during deployment, but the value passes through synthesis: anyone allowed `lambda:GetFunction` on the function that fills the secret can read it, it stays in the CDK assets bucket after you rotate it, and `cdk synth` prints a warning.
-   **GPU Instance Availability** -- The pipeline uses `BEST_FIT_PROGRESSIVE` allocation with multiple instance types (default: `g6e.4xlarge`, `g6e.12xlarge`, both with 48 GB NVIDIA L40S GPUs). Each job reserves one GPU and 8 vCPUs, and AWS Batch places it on the listed type with the lowest cost per vCPU that fits it, `g6e.4xlarge` with the defaults. A larger listed type is not a dependable fallback when that type lacks capacity: in a VAMS test in us-east-1 with one fine-tune queued, AWS Batch retried `g6e.4xlarge` for 41 minutes on `InsufficientInstanceCapacity` errors and launched no `g6e.12xlarge`, and the job waited in `RUNNABLE` until `g6e.4xlarge` capacity returned. Ensure your AWS Region has capacity for `g6e.4xlarge`, or for the type you list in its place. List a type only if its GPU has more than 24 GB of memory: the default fine-tune runs out of GPU memory on the 24 GB GPUs of `g5`, `g6` and `gr6` instances (see the GPU Selection tip under [Approximate Run Times](#approximate-run-times)).
-   **VPC Configuration** -- The pipeline deploys into private subnets with NAT Gateway for internet access (required for HuggingFace model downloads on first run). Ensure VPC endpoints are configured for Amazon S3, Amazon EFS, Amazon ECR, and Amazon Batch.
-   **Amazon EFS** -- The pipeline creates a shared Amazon EFS file system for model caching across AWS Batch instances.

:::warning[Availability outside the commercial partition]
The shipped `instanceTypes` values target commercial AWS Regions. The fine-tune model is sized for G6e (48 GB GPUs), which neither AWS GovCloud (US) Region nor the AWS European Sovereign Cloud offers, so with the shipped list deployment configuration validation refuses it there: AWS Batch could never start its jobs. It checks the list against the GPU instance families the Region offers, so a list that names an offered type is accepted with a warning, because VAMS has not run the fine-tune on one; it warns, too, about listed types the Region does not offer. The European Sovereign Cloud offers no GPU with more than 24 GB of memory. In every partition, validation checks that an enabled model variant names a non-empty `instanceTypes` array, and warns without failing when it names a type whose GPU has 24 GB of memory or less -- it does not check that the HuggingFace model download path is reachable from the partition, nor, outside AWS GovCloud (US) and the European Sovereign Cloud, that the types are offered in the deployment Region. Before you enable it in a Region outside the commercial partition, compare the configured instance types against the GPU instances the target Region offers, adjust them where they differ, and evaluate the pipeline in a non-production deployment.
:::

## Configuration

Add the following to your `config.json` under `app.pipelines`:

```json
{
    "app": {
        "pipelines": {
            "useNvidiaGr00t": {
                "enabled": true,
                "huggingFaceTokenSecretArn": "arn:aws:secretsmanager:us-east-1:111122223333:secret:team/hf-token-AbC123",
                "useCodeBuild": true,
                "useWarmInstances": false,
                "warmInstanceCount": 0,
                "modelsFinetune": {
                    "gr00tN1_5_3B": {
                        "enabled": true,
                        "autoRegisterWithVAMS": true,
                        "instanceTypes": ["g6e.4xlarge", "g6e.12xlarge"],
                        "maxVCpus": 192
                    }
                }
            }
        }
    }
}
```

| Option                                             | Default                           | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| -------------------------------------------------- | --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `enabled`                                          | `false`                           | Enable or disable the Gr00t fine-tuning pipeline deployment.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `huggingFaceToken`                                 | `""`                              | For test deployments; `huggingFaceTokenSecretArn` is recommended. HuggingFace Read access token value (e.g., `hf_xxxx`). CDK stores it in AWS Secrets Manager during deployment through the code of a Lambda function, so anyone allowed `lambda:GetFunction` on that function can read it and it stays in the CDK assets bucket after you rotate it; `cdk synth` prints a warning when it is set. **Required when enabled.**                                                                                                                                                                                                                                                                                                                                                           |
| `huggingFaceTokenSecretArn`                        | `""`                              | Recommended. Complete ARN of an existing AWS Secrets Manager secret that holds the HuggingFace Read access token as plain text, for example `arn:aws:secretsmanager:us-east-1:111122223333:secret:team/hf-token-AbC123`. Use it instead of `huggingFaceToken` so the token never enters the config file, the synthesized template or the CDK assets bucket. Set exactly one of the two. VAMS only reads this secret: it grants the pipeline's container execution role `secretsmanager:GetSecretValue` on this one ARN (and `kms:Decrypt` with the deployment key, through Secrets Manager and for this secret only, when `app.useKmsCmkEncryption` is on; a secret under a different customer managed key must allow that role in its key policy), and no deploy overwrites its value. |
| `useCodeBuild`                                     | `false`                           | Build container image via AWS CodeBuild + ECR instead of local Docker. Recommended for large GPU images.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `useWarmInstances`                                 | `false`                           | Keeps GPU instances running when idle for faster pipeline starts. **Warning:** Warm instances incur continuous compute costs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `warmInstanceCount`                                | `0`                               | Number of warm GPU instances to keep running when `useWarmInstances` is `true`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `modelsFinetune.gr00tN1_5_3B.enabled`              | `false`                           | Enable GR00T-N1.5-3B fine-tuning.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `modelsFinetune.gr00tN1_5_3B.autoRegisterWithVAMS` | `true`                            | Automatically register the pipeline and workflow with VAMS at deploy time.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `modelsFinetune.gr00tN1_5_3B.instanceTypes`        | `["g6e.4xlarge", "g6e.12xlarge"]` | EC2 GPU instance types for AWS Batch compute (BEST_FIT_PROGRESSIVE). Each job reserves one GPU and 8 vCPUs and is placed on the listed type with the lowest cost per vCPU that fits it; a larger type is not a dependable fallback when that type lacks capacity (see GPU Instance Availability under [Prerequisites](#prerequisites)). The default fine-tune needs a GPU with more than 24 GB of memory (both defaults have a 48 GB L40S). Validation warns about `g4dn`, `g5`, `g6`, `gr6` and `p3` types, whose GPUs have 24 GB or less.                                                                                                                                                                                                                                             |
| `modelsFinetune.gr00tN1_5_3B.maxVCpus`             | `192`                             | Maximum vCPUs for the AWS Batch compute environment. Controls concurrent job scaling ceiling.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

## Asset Structure

The pipeline operates at the asset level. Upload your training data as an asset with this structure:

```
asset/
  gr00t_config.json                    # Optional: highest-priority config override
  dataset/                             # Default dataset folder (LeRobot v2.1 format)
    meta/
      info.json                        # Dataset metadata (fps, features, shapes)
      episodes.jsonl                   # Episode index
      stats.json                       # Normalization statistics
      tasks.jsonl                      # Task descriptions
      modality.json                    # State/action/video channel mapping
    data/
      chunk-000/
        episode_000000.parquet         # State/action tabular data
    videos/
      chunk-000/
        observation.images.front/      # Front camera video episodes
        observation.images.wrist/      # Wrist camera video episodes
  gr00tOutput_N1.5-3B_trainingjob_20260409T143022_abc123/  # Previous run output (preserved)
    checkpoint-2000/
    checkpoint-4000/
    checkpoint-6000/
```

### Dataset Location

By default, the pipeline looks for training data in a `dataset/` subfolder within the asset. The dataset must be in **LeRobot v2.1 format** (containing `meta/`, `data/`, and `videos/` directories). This can be overridden:

-   **`gr00t_config.json`:** Set `"datasetPath": "my-custom-folder"` (Priority 1)
-   **Template configuration body:** Set `"datasetPath": "my-custom-folder"` (Priority 2)
-   **Asset metadata:** Set the `GROOT_DATASET_PATH` key (Priority 3)

### Assets Stored Inside the Run Asset

An asset can be stored inside the S3 location of another asset (for example assets synced from folders of one bucket, or an asset registered on a folder of an existing bucket). A run on the outer asset downloads only the outer asset's own files: the files of every asset stored inside it are left out of the dataset download, of the checkpoint discovery and of the checkpoint download, whatever the role of the user who started the run. VAMS lists those assets in the run's input manifest (`assetNestedLocations`), and the container reads that list from the manifest, never from the pipeline definition.

-   A `datasetPath` that names a folder of an asset stored inside the run asset (set in the template, in the asset metadata or in `gr00t_config.json`) fails the run with a message, before training starts. The default `dataset` folder counts too when another asset holds it. Run the pipeline on that asset instead, or move the dataset into the run asset.
-   An evaluation never picks a `gr00tOutput_*` folder that another asset holds as the newest checkpoint, and a `checkpointFolder` that names a folder another asset holds fails the run. A `checkpointFolder` must be a plain folder path within the asset (no URI scheme, backslash, absolute path, control character, `.`, `..` or empty segment, encoded `%2e`, `%2f` or `%5c`, and at most 1,024 bytes). It does not have to start with `gr00tOutput_`, so a checkpoint you placed in the asset yourself can be evaluated.
-   The run needs the list. While the asset location index is not ready, when its read fails, or when more than 2,000 assets are stored inside the run asset, the run fails before its GPU job starts with a message that names these causes. After an upgrade from a release without the index, run the `assetLocationIndex` migration step before starting a GR00T run.
-   The container logs only how many locations it left out and, if its check of the downloaded files finds one that belongs to another asset, how many files it removed before it stops the run. It never logs a file name of another asset.
-   Each pattern the container hands to `aws s3 sync` is checked for every downloaded file, so a run on an asset with very many files and nested assets spends extra time in the download step (about 10 seconds per 2,000 files for 2,000 stored locations on one core).

### gr00t_config.json

Place a `gr00t_config.json` file in the asset root to override all training parameters. All fields are optional -- only specified fields override lower-priority sources.

```json
{
    "datasetPath": "dataset",
    "dataConfig": "so100_dualcam",
    "baseModelPath": "nvidia/GR00T-N1.5-3B",
    "maxSteps": 6000,
    "batchSize": 32,
    "learningRate": 1e-4,
    "weightDecay": 1e-5,
    "warmupRatio": 0.05,
    "saveSteps": 2000,
    "numGpus": 1,
    "loraRank": 0,
    "loraAlpha": 16,
    "loraDropout": 0.1,
    "tuneLlm": false,
    "tuneVisual": false,
    "tuneProjector": true,
    "tuneDiffusionModel": true,
    "embodimentTag": "new_embodiment",
    "videoBackend": "torchvision_av"
}
```

## Training Parameters

All training parameters can be set via `gr00t_config.json` (Priority 1), the template configuration body (Priority 2), or asset metadata (Priority 3). If not specified anywhere, built-in defaults are used.

| Parameter            | Default                | Asset Metadata Key           | Description                                                                                                                                                                                                                                                                                                                         |
| -------------------- | ---------------------- | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `datasetPath`        | `dataset`              | `GROOT_DATASET_PATH`         | Path to the dataset folder within the asset                                                                                                                                                                                                                                                                                         |
| `dataConfig`         | `so100_dualcam`        | `GROOT_DATA_CONFIG`          | Named data configuration for the modality mapping: one of the names in [Supported Data Configs](#supported-data-configs)                                                                                                                                                                                                            |
| `baseModelPath`      | `nvidia/GR00T-N1.5-3B` | `GROOT_BASE_MODEL_PATH`      | HuggingFace model to fine-tune. Can point to a previously fine-tuned checkpoint                                                                                                                                                                                                                                                     |
| `maxSteps`           | `6000`                 | `GROOT_MAX_STEPS`            | Total training steps. A whole number from 1 to 1,000,000                                                                                                                                                                                                                                                                            |
| `batchSize`          | `32`                   | `GROOT_BATCH_SIZE`           | Batch size per GPU. A whole number from 1 to 1,024                                                                                                                                                                                                                                                                                  |
| `learningRate`       | `1e-4`                 | `GROOT_LEARNING_RATE`        | Learning rate. A number greater than 0 and at most 1, such as `1e-4`                                                                                                                                                                                                                                                                |
| `weightDecay`        | `1e-5`                 | `GROOT_WEIGHT_DECAY`         | Weight decay for regularization. A number from 0 to 1                                                                                                                                                                                                                                                                               |
| `warmupRatio`        | `0.05`                 | `GROOT_WARMUP_RATIO`         | Fraction of training steps for warmup. A number from 0 to 1                                                                                                                                                                                                                                                                         |
| `saveSteps`          | `2000`                 | `GROOT_SAVE_STEPS`           | Save checkpoint every N steps. A whole number from 1 to 1,000,000                                                                                                                                                                                                                                                                   |
| `numGpus`            | `1`                    | `GROOT_NUM_GPUS`             | Number of training processes. Each job reserves one GPU and sees only that GPU, so concurrent jobs on a multi-GPU instance never share one. Any other value is refused when the run starts with `numGpus must be 1: each fine-tune job uses 1 GPU` ([#1840](https://github.com/awslabs/visual-asset-management-system/issues/1840)) |
| `loraRank`           | `0` (disabled)         | `GROOT_LORA_RANK`            | LoRA rank. A whole number from 0 to 1,024; set above 0 to enable LoRA fine-tuning (e.g., 32 or 64)                                                                                                                                                                                                                                  |
| `loraAlpha`          | `16`                   | `GROOT_LORA_ALPHA`           | LoRA alpha scaling factor. A whole number from 1 to 4,096                                                                                                                                                                                                                                                                           |
| `loraDropout`        | `0.1`                  | `GROOT_LORA_DROPOUT`         | LoRA dropout rate. A number from 0 to 1                                                                                                                                                                                                                                                                                             |
| `tuneLlm`            | `false`                | `GROOT_TUNE_LLM`             | Fine-tune the LLM backbone: `true` or `false`                                                                                                                                                                                                                                                                                       |
| `tuneVisual`         | `false`                | `GROOT_TUNE_VISUAL`          | Fine-tune the vision tower: `true` or `false`                                                                                                                                                                                                                                                                                       |
| `tuneProjector`      | `true`                 | `GROOT_TUNE_PROJECTOR`       | Fine-tune the action head projector: `true` or `false`                                                                                                                                                                                                                                                                              |
| `tuneDiffusionModel` | `true`                 | `GROOT_TUNE_DIFFUSION_MODEL` | Fine-tune the action head diffusion model (DiT): `true` or `false`                                                                                                                                                                                                                                                                  |
| `embodimentTag`      | `new_embodiment`       | `GROOT_EMBODIMENT_TAG`       | Embodiment type tag for the dataset: `new_embodiment`, `gr1`, `oxe_droid` or `agibot_genie1`                                                                                                                                                                                                                                        |
| `videoBackend`       | `torchvision_av`       | `GROOT_VIDEO_BACKEND`        | Video loading backend: `torchvision_av`, `decord` or `opencv`. An evaluation accepts `torchvision_av` or `decord`                                                                                                                                                                                                                   |

Whole numbers are JSON numbers or text of decimal digits (`"6000"`), numbers are JSON numbers or decimal text (`"1e-4"`), and `true` and `false` are JSON booleans or text in any case. A blank value counts as unset. A value outside its accepted form fails the run with a message that names the field: a value from the template configuration body or asset metadata is refused before the AWS Batch job is queued, and a value from `gr00t_config.json` is refused by the job before it downloads a checkpoint or starts training.

### Evaluation Parameters

The `gr00t-evaluate-default` template (`"mode": "evaluate"`) scores a checkpoint on the asset with the upstream evaluation script. It reads `datasetPath`, `dataConfig`, `embodimentTag` and `videoBackend` from the table above and these fields, set in the template configuration body or `gr00t_config.json`:

| Parameter             | Default                                                 | Description                                                                                                                                                                                                                      |
| --------------------- | ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `checkpointFolder`    | the newest `gr00tOutput_*` folder                       | Folder within the asset that holds the checkpoint to evaluate. See [Assets Stored Inside the Run Asset](#assets-stored-inside-the-run-asset) for its form                                                                        |
| `evalTrajectories`    | `5`                                                     | Recorded episodes to replay. A whole number from 1 to 10,000                                                                                                                                                                     |
| `evalSteps`           | `150`                                                   | Timesteps of each episode to evaluate. A whole number from 1 to 100,000                                                                                                                                                          |
| `evalStartTrajectory` | `0`                                                     | Index of the first episode to replay. A whole number from 0 to 1,000,000                                                                                                                                                         |
| `evalModalityKeys`    | the action groups of the dataset's `meta/modality.json` | Action groups to score, as a JSON list or one comma-separated string: at most 16 different names, each 1 to 64 letters, digits, `_` or `.`, not starting with `.`. Action group names read from the dataset follow the same form |

### Model Invalidation

To force re-download of the base model from HuggingFace (clearing both EFS and S3 caches), set `INVALIDATE_GROOT_MODELS` to `"true"` in the template configuration body the run uses.

## Fine-Tuning Modes

### LoRA Fine-Tuning

LoRA (Low-Rank Adaptation) fine-tunes a small number of additional parameters while keeping the base model frozen. This is faster, uses less memory, and works well on single-GPU instances. The default fine-tune template does not use LoRA (`loraRank` 0); set `loraRank` above 0 to turn it on. VAMS has not measured whether a LoRA run fits a 24 GB GPU.

**Recommended settings:**

```json
{
    "loraRank": 32,
    "loraAlpha": 64,
    "tuneLlm": false,
    "tuneVisual": false,
    "tuneProjector": false,
    "tuneDiffusionModel": false,
    "numGpus": 1,
    "batchSize": 32
}
```

### Full Fine-Tuning

Full fine-tuning updates all selected model components and needs more GPU memory than LoRA. The job reserves one GPU. VAMS has not measured a fine-tune of every component on one 48 GB GPU; if the run runs out of GPU memory, lower `batchSize`.

**Recommended settings:**

```json
{
    "loraRank": 0,
    "tuneLlm": true,
    "tuneVisual": true,
    "tuneProjector": true,
    "tuneDiffusionModel": true,
    "numGpus": 1,
    "batchSize": 8
}
```

### Selective Component Tuning

You can selectively enable fine-tuning for specific model components:

| Component        | Parameter            | Description                                    |
| ---------------- | -------------------- | ---------------------------------------------- |
| LLM backbone     | `tuneLlm`            | Language model backbone                        |
| Vision tower     | `tuneVisual`         | Visual feature extraction                      |
| Action projector | `tuneProjector`      | Maps LLM features to action space              |
| Diffusion model  | `tuneDiffusionModel` | Flow-matching diffusion head for action output |

By default, only the action head components (`tuneProjector` and `tuneDiffusionModel`) are fine-tuned. This provides a good balance of training speed and task adaptation.

## Output Format

Training outputs are stored in a structured folder within the asset:

```
gr00tOutput_N1.5-3B_trainingjob_20260409T143022_abc123/
  checkpoint-2000/
    model files and training state
  checkpoint-4000/
    model files and training state
  checkpoint-6000/
    model files and training state
```

-   **Folder naming:** `gr00tOutput_{MODEL}_{trainingjob}_{TIMESTAMP}_{JOBID}` where MODEL is the short model name (e.g., `N1.5-3B`), TIMESTAMP is `YYYYMMDDTHHMMSS`, and JOBID is the first segment of the AWS Batch job ID.
-   **All checkpoints included:** Intermediate checkpoints saved at every `saveSteps` interval are included, allowing comparison or resumption from any point.
-   **Previous outputs preserved:** When the pipeline runs again, previous `gr00tOutput_*` folders in the asset are not deleted. They are only excluded from the local download to avoid unnecessary data transfer.

## Supported Data Configs

The `dataConfig` parameter selects a predefined modality mapping that tells the model how to interpret the dataset's state, action, and video channels. It must be one of these names:

| Data Config                   | Robot Platform          | Cameras                    | Description                                          |
| ----------------------------- | ----------------------- | -------------------------- | ---------------------------------------------------- |
| `so100_dualcam`               | SO-100                  | Front + Wrist              | Standard dual-camera setup (default)                 |
| `so100`                       | SO-100                  | Webcam                     | Single-camera setup                                  |
| `fourier_gr1_arms_only`       | Fourier GR-1            | Ego view                   | Arms and hands                                       |
| `fourier_gr1_arms_waist`      | Fourier GR-1            | Ego view                   | Arms, hands and waist                                |
| `fourier_gr1_full_upper_body` | Fourier GR-1            | Front view                 | Arms, hands, waist and neck                          |
| `bimanual_panda_gripper`      | Two Franka Panda arms   | Two wrist + front          | End-effector pose and gripper of each arm            |
| `bimanual_panda_hand`         | Two Franka Panda arms   | Two wrist + ego            | End-effector pose and hand of each arm               |
| `single_panda_gripper`        | Franka Panda            | Left + right + wrist       | End-effector pose, gripper and base motion           |
| `unitree_g1`                  | Unitree G1              | RealSense view             | Arms and hands                                       |
| `unitree_g1_full_body`        | Unitree G1              | RealSense view             | Arms and hands, with legs and waist in the state     |
| `oxe_droid`                   | Open X-Embodiment DROID | Two exterior + wrist       | End-effector deltas and gripper                      |
| `agibot_genie1`               | AgiBot Genie-1          | Head + left and right hand | Arm joints, effectors, head, waist and base velocity |

:::note[Custom Data Configs]
If your dataset uses a non-standard modality mapping, include a `meta/modality.json` file in your dataset directory. The modality file defines the state/action dimensions and video channel mappings for your specific robot configuration.
:::

## Use Cases

-   **Robot Manipulation** -- Fine-tune for pick-and-place, insertion, pouring, and other manipulation tasks
-   **Custom Embodiments** -- Adapt the model to new robot hardware configurations
-   **Domain Adaptation** -- Specialize the model for specific environments (kitchen, warehouse, lab)
-   **LoRA Experimentation** -- Quickly iterate on task-specific adaptations with minimal compute
-   **Multi-Dataset Training** -- Combine multiple datasets for broader skill coverage
