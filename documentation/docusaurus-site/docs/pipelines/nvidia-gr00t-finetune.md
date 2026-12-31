# NVIDIA Gr00t Fine-Tuning Pipeline

The NVIDIA Gr00t fine-tuning pipeline fine-tunes an NVIDIA GR00T vision-language-action model for embodied AI and robotics on a robot demonstration dataset stored in a VAMS asset. It runs on GPU-accelerated AWS Batch instances, downloads the training data from the asset, and writes the model checkpoints back to the asset.

The pipeline fine-tunes **GR00T N1.7** (`nvidia/GR00T-N1.7-3B`, configuration key `gr00tN1_7_3B`) with Isaac-GR00T, and evaluates its checkpoints offline. VAMS v2.8.0 replaced the GR00T N1.5 pipeline with it. To upgrade a deployment that ran GR00T N1.5, see [Upgrading from GR00T N1.5](#upgrading-from-gr00t-n15).

## Overview

| Property               | Value                                                                                                    |
| ---------------------- | -------------------------------------------------------------------------------------------------------- |
| **Model**              | `nvidia/GR00T-N1.7-3B` (about 3.1 billion parameters), with the `nvidia/Cosmos-Reason2-2B` VLM backbone  |
| **Pipeline ID**        | `nvidia-gr00t-finetune-n1-7-3b` (workflow "NVIDIA Gr00t N1.7 3B Fine-Tuning", category VLA Training)     |
| **Configuration flag** | `app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled`                                       |
| **Execution type**     | Lambda (asynchronous with callback)                                                                      |
| **Pipeline scope**     | Asset-level (downloads entire asset, not individual files)                                               |
| **Input**              | GR00T LeRobot v2.x dataset in the `dataset/` subfolder + optional `gr00t_config.json`                    |
| **Output**             | Model checkpoints in `gr00tOutput_N1.7-3B_trainingjob_{TIMESTAMP}_{JOBID}/`                              |
| **Upstream code**      | [Isaac-GR00T](https://github.com/NVIDIA/Isaac-GR00T) `main` (GR00T N1.7) pinned at a commit in the image |
| **Timeout**            | 8 hours (AWS Batch job), 8 hours (VAMS workflow task token)                                              |

### Approximate Run Times

| Phase                          | Duration (g6e.4xlarge, 1 GPU)            | Notes                                                                                                            |
| ------------------------------ | ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Cold start (instance launch)   | 3-10 min                                 | Skipped if `useWarmInstances` is enabled                                                                         |
| Container image pull           | About 2 min, then about 1.5 min to start | The image is about 11.1 GB in Amazon ECR and 20.6 GB uncompressed                                                |
| Model download (first run)     | About 1.5 min                            | About 11.8 GB from Hugging Face (6.9 GB model, 4.9 GB backbone); later runs read the EFS cache                   |
| Training (200 steps, batch 32) | 10-15 min                                | About 0.9 s per step on one L40S, plus model load, dataset statistics and two checkpoint saves (`saveSteps` 100) |
| Checkpoint upload to S3        | About 3 min                              | 63.7 GB for that run: the final model (12.6 GB) and two checkpoints of 25.5 GB each, optimizer state included    |

:::tip[GPU Selection]
Isaac-GR00T's hardware recommendation for the default fine-tune (projector, diffusion model and VL layer norm tuned; language and vision backbones frozen) is one GPU with 40 GB of memory or more, with a peak under about 35 GB; tuning the language or vision backbone (`tuneLlm`, `tuneVisual`) needs 80 GB or more. Each AWS Batch job reserves one GPU. The default `instanceTypes` are `g6e.4xlarge` and `g6e.12xlarge` (48 GB NVIDIA L40S). Where G6e is not offered, list a P-family type: `p5.4xlarge` (1 H100, 80 GB) where offered, `p4de.24xlarge` (A100, 80 GB), or `p4d.24xlarge` (A100, 40 GB) for the default fine-tune only. The prebuilt flash-attn wheel needs an Ampere or newer GPU. Deployment configuration validation refuses an N1.7 `instanceTypes` list that names a type below that bar: the `g3`, `g4ad`, `g4dn`, `g5`, `g5g`, `g6`, `g6f`, `gr6`, `gr6f`, `p2`, `p3` and `p3dn` families (24 GB or less, or older than Ampere, such as the 32 GB V100 of `p3dn`).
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
aws cloudformation describe-stacks --stack-name <your-stack-name> --query "Stacks[0].Outputs[?contains(OutputKey,'Gr00tFinetuneN17CodeBuildProject')].OutputValue" --output text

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

1. **Model Download and Caching (First Run Only)** -- On the first run, the container downloads `nvidia/GR00T-N1.7-3B` and its `nvidia/Cosmos-Reason2-2B` backbone from Hugging Face to Amazon EFS. Later runs read them from EFS, or restore them from the Amazon S3 model cache bucket (see [Model Cache and Image](#model-cache-and-image)).

2. **Asset Download** -- The container downloads all asset files from S3 to a local working directory, excluding any previous training output folders (`gr00tOutput_*`) and the files of assets stored inside the run's asset (see [Assets Stored Inside the Run Asset](#assets-stored-inside-the-run-asset)). Previous outputs are never deleted from S3 -- they are only excluded from the local download.

3. **Configuration Resolution** -- The training configuration resolves through the priority order of [Configuration Precedence](#configuration-precedence), and every value is checked before the GPU work starts.

4. **Fine-Tuning (AWS Batch on GPU Instances)** -- The container checks the dataset layout, loads the base model from Amazon EFS and runs Isaac-GR00T's `gr00t/experiment/launch_finetune.py` on the one GPU the job reserves.

5. **Output Upload** -- While training runs, the output folder is synced to the execution's staging prefix every 5 minutes; the workflow copies it onto the asset as `gr00tOutput_N1.7-3B_trainingjob_{TIMESTAMP}_{JOBID}/` when the run succeeds (see [Output Format](#output-format)).

6. **Model Cache Backup** -- After a successful run, the Hugging Face model cache on Amazon EFS is backed up to the S3 model cache bucket.

## Quick Start

Follow these steps to test the pipeline with a small example dataset.

### 1. Download an example dataset

Isaac-GR00T's [`demo_data/cube_to_bowl_5`](https://github.com/NVIDIA/Isaac-GR00T/tree/main/demo_data/cube_to_bowl_5) dataset (SO-101 arm, 5 episodes, front and wrist cameras, GR00T LeRobot v2.1 with `meta/modality.json`, Apache-2.0) is one the `so100` modality configuration of the default template reads. It is stored with Git LFS:

```bash
GIT_LFS_SKIP_SMUDGE=1 git clone https://github.com/NVIDIA/Isaac-GR00T.git
cd Isaac-GR00T
git lfs pull --include "demo_data/cube_to_bowl_5/**"
```

### 2. Organize the asset folder

Place the dataset contents (`meta/`, `data/` and `videos/`) inside a `dataset/` subfolder:

```
(asset root)
  dataset/                           # Default datasetPath
    meta/
      info.json                      # codebase_version v2.0 or v2.1
      modality.json                  # State, action, video and annotation column mapping
      episodes.jsonl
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

`meta/stats.json` is not needed: the fine-tune and the evaluation compute the statistics in their own copy of the dataset.

### 3. Upload to VAMS

1. Create a new asset in any VAMS database.
2. Upload the `dataset/` folder and all its contents to the asset, preserving the folder structure.

### 4. Run the pipeline

1. Navigate to the asset in VAMS.
2. Open the Pipelines/Workflows panel.
3. Select **"NVIDIA Gr00t N1.7 3B Fine-Tuning"**.
4. Select the "GR00T N1.7 fine-tuning (SO-100)" template (`gr00t-n1-7-finetune-default`) and run it. Its configuration body is set up for an SO-100/SO-101 dataset with front and wrist cameras (`modalityConfig` `so100`, `embodimentTag` `new_embodiment`, `maxSteps` 2000, `saveSteps` 1000).

For a faster smoke test, override these values in the template configuration body on the execute screen:

```json
{
    "maxSteps": "200",
    "saveSteps": "100"
}
```

On one L40S (`g6e.4xlarge`) the 200 steps take 10-15 minutes of training, plus instance start, image pull and model download (see [Approximate Run Times](#approximate-run-times)).

### 5. Expected output

A new folder appears in the asset after the run succeeds:

```
gr00tOutput_N1.7-3B_trainingjob_20261228T101500_abc123/
  config.json, model-*.safetensors, ...   # the final model
  checkpoint-100/
  checkpoint-200/
```

Run the "Evaluate a GR00T N1.7 checkpoint" template (`gr00t-n1-7-evaluate-default`) with **Checkpoint folder** blank to score the newest one (see [Evaluation](#evaluation)).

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

:::warning[License Notice]
The `nvidia/GR00T-N1.7-3B` model and its `nvidia/Cosmos-Reason2-2B` backbone are licensed under the [NVIDIA Open Model License](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/), which allows commercial use. The model is Built on NVIDIA Cosmos. A redistribution of the model or of a derivative of it carries a copy of the license and the notice "Licensed by NVIDIA Corporation under the NVIDIA Open Model License". The Isaac-GR00T code the image runs is Apache-2.0. Refer to your legal team before enabling this pipeline. See the `NOTICE.md` file at the repository root for details.
:::

-   **Hugging Face account** -- Create an account at [huggingface.co](https://huggingface.co/).
-   **Accept the backbone licence** -- `nvidia/Cosmos-Reason2-2B` is a gated repository. Sign in to Hugging Face with the token's account and accept its licence on the model page, or the fine-tune fails when it loads the backbone:

    | Model                                                                       | Purpose                          | License                   | Gated |
    | --------------------------------------------------------------------------- | -------------------------------- | ------------------------- | ----- |
    | [nvidia/GR00T-N1.7-3B](https://huggingface.co/nvidia/GR00T-N1.7-3B)         | Base model for fine-tuning       | NVIDIA Open Model License | No    |
    | [nvidia/Cosmos-Reason2-2B](https://huggingface.co/nvidia/Cosmos-Reason2-2B) | VLM backbone the fine-tune loads | NVIDIA Open Model License | Yes   |

-   **HuggingFace Token** -- Generate a Read access token from your HuggingFace account settings. Store it in AWS Secrets Manager yourself (a plain-text secret whose value is the token) and set `huggingFaceTokenSecretArn` to the secret's complete ARN. This is the recommended setup: VAMS creates no secret and writes nothing to yours, the token never enters the config file or the CDK assets bucket, and a token you rotate stays in place across deployments. The secret must be in the deployment Region; replicate it there to use a token held in another Region.
    For a test deployment you can put the token value in `huggingFaceToken` instead (set exactly one of the two). VAMS then creates the secret and fills it during deployment, but the value passes through synthesis: anyone allowed `lambda:GetFunction` on the function that fills the secret can read it, it stays in the CDK assets bucket after you rotate it, and `cdk synth` prints a warning.
-   **GPU Instance Availability** -- The pipeline uses `BEST_FIT_PROGRESSIVE` allocation with multiple instance types (default: `g6e.4xlarge`, `g6e.12xlarge`, both with 48 GB NVIDIA L40S GPUs). Each job reserves one GPU and 8 vCPUs, and AWS Batch places it on the listed type with the lowest cost per vCPU that fits it, `g6e.4xlarge` with the defaults. A larger listed type is not a dependable fallback when that type lacks capacity: in a VAMS test in us-east-1 with one fine-tune queued, AWS Batch retried `g6e.4xlarge` for 41 minutes on `InsufficientInstanceCapacity` errors and launched no `g6e.12xlarge`, and the job waited in `RUNNABLE` until `g6e.4xlarge` capacity returned. Ensure your AWS Region has capacity for `g6e.4xlarge`, or for the type you list in its place, and list only types the [GPU Selection](#approximate-run-times) tip allows.
-   **VPC Configuration** -- The pipeline deploys into private subnets with NAT Gateway for internet access (required for HuggingFace model downloads on first run). Ensure VPC endpoints are configured for Amazon S3, Amazon EFS, Amazon ECR, and Amazon Batch.
-   **Amazon EFS** -- The pipeline creates a shared Amazon EFS file system for model caching across AWS Batch instances.

:::warning[Availability outside the commercial partition]
The shipped `instanceTypes` values target commercial AWS Regions. Neither AWS GovCloud (US) Region nor the AWS European Sovereign Cloud offers G6e, the family of the default list, so with the shipped list deployment configuration validation refuses the pipeline there: AWS Batch could never start its jobs. Where the Region offers a type GR00T N1.7 can run on, list it instead (in AWS GovCloud (US), for example `p4d`, `p5` or `p6-b200` types where the Region offers them); the European Sovereign Cloud offers no GPU with more than 24 GB of memory. In every partition, validation checks that the enabled model names a non-empty `instanceTypes` array and refuses a type GR00T N1.7 cannot run on (see the GPU Selection tip). It checks the list against the GPU instance families the Region offers; it accepts an offered type with a warning, because VAMS has not run the fine-tune on one, and it warns about listed types the Region does not offer. It does not check that the Hugging Face model download path is reachable from the partition, nor, outside AWS GovCloud (US) and the European Sovereign Cloud, that the types are offered in the deployment Region. Before you enable the pipeline in a Region outside the commercial partition, compare the configured instance types against the GPU instances the target Region offers, adjust them where they differ, and evaluate the pipeline in a non-production deployment.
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
                    "gr00tN1_7_3B": {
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
| `modelsFinetune.gr00tN1_7_3B.enabled`              | `false`                           | Enable GR00T-N1.7-3B fine-tuning. A configuration written before v2.8.0 has no `gr00tN1_7_3B` block; it gets the block off. With `enabled` on, this model must be enabled.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `modelsFinetune.gr00tN1_7_3B.autoRegisterWithVAMS` | `true`                            | Register the pipeline, workflow and templates with VAMS at deploy time.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `modelsFinetune.gr00tN1_7_3B.instanceTypes`        | `["g6e.4xlarge", "g6e.12xlarge"]` | EC2 GPU instance types of the N1.7 AWS Batch compute environment (BEST_FIT_PROGRESSIVE). Must be a non-empty array; validation refuses types below an Ampere-generation GPU with 40 GB (the families listed in the GPU selection tip) and checks the list against the GPU families the Region offers.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `modelsFinetune.gr00tN1_7_3B.maxVCpus`             | `192`                             | Maximum vCPUs of the N1.7 compute environment; must be greater than 0. A value below 96 is raised to 96.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

With `useCodeBuild` on, the image is built by its own AWS CodeBuild project; its name is the stack output whose key contains `Gr00tFinetuneN17CodeBuildProject`. A failed build does not fail the deployment, so read the build status before the first run (see [CodeBuild](#codebuild-recommended)).

### Configuration Precedence

Each training value resolves through a 3-tier priority:

-   **Priority 1 (highest):** `gr00t_config.json` file in the asset root
-   **Priority 2:** The configuration body of the pipeline template the run uses
-   **Priority 3:** Asset metadata keys (for example `GROOT_MAX_STEPS`, `GROOT_BATCH_SIZE`)
-   **Default:** Built-in defaults for all parameters

The template body takes precedence over asset metadata because it is what the operator supplies on the execute screen, while the metadata keys are a standing default saved on the asset. A field left blank in the template falls through to the metadata value. The `gr00t_config.json` file is merged last, inside the container, so it overrides both.

### Asset Structure

The pipeline operates at the asset level. Upload your training data as an asset with this structure:

```
asset/
  gr00t_config.json                    # Optional: highest-priority config override
  dataset/                             # Default dataset folder (GR00T LeRobot v2.x)
    meta/
      info.json                        # Dataset metadata (fps, features, shapes)
      modality.json                    # State/action/video channel mapping
      episodes.jsonl                   # Episode index
      tasks.jsonl                      # Task descriptions
    data/
      chunk-000/
        episode_000000.parquet         # State/action tabular data
    videos/
      chunk-000/
        observation.images.front/      # Front camera video episodes
        observation.images.wrist/      # Wrist camera video episodes
  gr00tOutput_N1.7-3B_trainingjob_20261227T143022_abc123/  # Previous run output (preserved)
```

### Dataset Location

By default, the pipeline looks for training data in a `dataset/` subfolder within the asset. This can be overridden:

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

Place a `gr00t_config.json` file in the asset root to override training parameters. All fields are optional -- only specified fields override lower-priority sources. A file that is not readable as a JSON object fails the run rather than being ignored, and a blank value counts as unset.

```json
{
    "datasetPath": "dataset",
    "modalityConfig": "so100",
    "embodimentTag": "new_embodiment",
    "baseModelPath": "nvidia/GR00T-N1.7-3B",
    "maxSteps": 2000,
    "batchSize": 32,
    "learningRate": 1e-4,
    "weightDecay": 1e-5,
    "warmupRatio": 0.05,
    "saveSteps": 1000,
    "numGpus": 1,
    "stateDropoutProb": 0.2,
    "tuneLlm": false,
    "tuneVisual": false,
    "tuneProjector": true,
    "tuneDiffusionModel": true
}
```

### Model Invalidation

To force a fresh download of `nvidia/GR00T-N1.7-3B` and `nvidia/Cosmos-Reason2-2B` from Hugging Face (clearing the N1.7 caches on Amazon EFS and in Amazon S3), set `INVALIDATE_GROOT_MODELS` to `"true"` in the template configuration body the run uses.

## Dataset

The fine-tune reads a GR00T LeRobot v2.x dataset: `meta/info.json` with `codebase_version` `v2.0` or `v2.1`, `meta/modality.json` (the state, action, video and annotation column mapping), `meta/episodes.jsonl`, `meta/tasks.jsonl`, `data/` and `videos/`. Isaac-GR00T's [`demo_data/cube_to_bowl_5`](https://github.com/NVIDIA/Isaac-GR00T/tree/main/demo_data/cube_to_bowl_5) (SO-101, 5 episodes, two cameras) is a small example that the `so100` modality configuration reads. The container checks the layout before any GPU work:

-   A dataset without `meta/info.json` or `meta/modality.json` fails the run with a message that names the missing file.
-   A LeRobot v3 dataset fails the run with a message that names Isaac-GR00T's `scripts/lerobot_conversion/convert_v3_to_v2.py`; convert the dataset with it and upload the result.
-   The loader writes `meta/stats.json` and `meta/relative_stats.json` into the run's local copy of the dataset, never into the asset. An evaluation computes them in its own copy too, so a dataset does not have to ship them.

## Robot Description and Embodiment Tag

A run names the robot with one of two settings:

-   **`modalityConfig`** -- a built-in modality configuration, for a robot fine-tuned with the `new_embodiment` tag. Each name maps to a file of the image's own Isaac-GR00T clone; no Python file from the asset is ever run.

    | `modalityConfig` | Isaac-GR00T file                                              | Robot                                                               |
    | ---------------- | ------------------------------------------------------------- | ------------------------------------------------------------------- |
    | `so100`          | `examples/SO100/so100_config.py`                              | SO-100 / SO-101 arm, front and wrist cameras (the template default) |
    | `so101_mask`     | `examples/mask-guided-background-suppression/so101_config.py` | SO-101 arm with segmentation-mask videos for background suppression |
    | `rebot_b601_dm`  | `examples/rebot-arm-dm/rebot_config.py`                       | Seeed reBot Arm B601 DM, front and side cameras                     |

-   **`embodimentTag`** -- a GR00T N1.7 embodiment tag, by name or value, in any case (for example `NEW_EMBODIMENT` or `new_embodiment`). With `new_embodiment` a `modalityConfig` is required. A tag upstream registers a configuration for (`oxe_droid_relative_eef_relative_joint`, `libero_sim`, `simpler_env_widowx`, `simpler_env_google`, `unitree_g1_sonic`, `unitree_g1_full_body_with_waist_height_nav_cmd`, `robocasa_panda_omron`, `robocasa_gr1_tabletop`) runs with `modalityConfig` empty; naming a built-in configuration with such a tag fails the run. A GR00T N1.5 tag such as `gr1` fails the run before the GPU job is queued, with a message that points to `new_embodiment` and to this list.

A robot that none of the built-in configurations describes is not supported yet.

## Training Parameters

All training parameters can be set in `gr00t_config.json` (priority 1), the template configuration body (priority 2) or asset metadata (priority 3); see [Configuration Precedence](#configuration-precedence).

| Parameter                   | Default                         | Asset Metadata Key                  | Description                                                                                                                                                                                                                                                                                                    |
| --------------------------- | ------------------------------- | ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `datasetPath`               | `dataset`                       | `GROOT_DATASET_PATH`                | Path to the dataset folder within the asset                                                                                                                                                                                                                                                                    |
| `modalityConfig`            | empty (`so100` in the template) | `GROOT_MODALITY_CONFIG`             | Built-in modality configuration (see above)                                                                                                                                                                                                                                                                    |
| `embodimentTag`             | `new_embodiment`                | `GROOT_EMBODIMENT_TAG`              | GR00T N1.7 embodiment tag                                                                                                                                                                                                                                                                                      |
| `baseModelPath`             | `nvidia/GR00T-N1.7-3B`          | `GROOT_BASE_MODEL_PATH`             | Base model: an `nvidia/` Hugging Face repository (or an owner the deployment allows), or an absolute path to a model the container has; a repository of another GR00T release (for example `nvidia/GR00T-N1.5-3B`) or a local model whose `config.json` is not an N1.7 model fails the run before any download |
| `maxSteps`                  | `2000`                          | `GROOT_MAX_STEPS`                   | Total training steps                                                                                                                                                                                                                                                                                           |
| `batchSize`                 | `32`                            | `GROOT_BATCH_SIZE`                  | Global batch size (one GPU)                                                                                                                                                                                                                                                                                    |
| `learningRate`              | `1e-4`                          | `GROOT_LEARNING_RATE`               | Learning rate                                                                                                                                                                                                                                                                                                  |
| `weightDecay`               | `1e-5`                          | `GROOT_WEIGHT_DECAY`                | Weight decay                                                                                                                                                                                                                                                                                                   |
| `warmupRatio`               | `0.05`                          | `GROOT_WARMUP_RATIO`                | Fraction of training steps for warm-up                                                                                                                                                                                                                                                                         |
| `saveSteps`                 | `1000`                          | `GROOT_SAVE_STEPS`                  | Save a checkpoint every N steps (upstream keeps the newest 5)                                                                                                                                                                                                                                                  |
| `numGpus`                   | `1`                             | `GROOT_NUM_GPUS`                    | Must be 1: each job reserves one GPU                                                                                                                                                                                                                                                                           |
| `stateDropoutProb`          | `0.2`                           | `GROOT_STATE_DROPOUT_PROB`          | Dropout on the state input; lower it if the task relies on proprioceptive state                                                                                                                                                                                                                                |
| `gradientAccumulationSteps` | `1`                             | `GROOT_GRADIENT_ACCUMULATION_STEPS` | Forward passes per optimizer step                                                                                                                                                                                                                                                                              |
| `numShardsPerEpoch`         | upstream default                | `GROOT_NUM_SHARDS_PER_EPOCH`        | Dataset shards per epoch; lower it to use less host memory                                                                                                                                                                                                                                                     |
| `dataloaderNumWorkers`      | `4`                             | `GROOT_DATALOADER_NUM_WORKERS`      | Data loading processes                                                                                                                                                                                                                                                                                         |
| `tuneLlm`                   | `false`                         | `GROOT_TUNE_LLM`                    | Fine-tune the language backbone (needs an 80 GB GPU)                                                                                                                                                                                                                                                           |
| `tuneVisual`                | `false`                         | `GROOT_TUNE_VISUAL`                 | Fine-tune the vision encoder (needs an 80 GB GPU)                                                                                                                                                                                                                                                              |
| `tuneProjector`             | `true`                          | `GROOT_TUNE_PROJECTOR`              | Fine-tune the multimodal projector                                                                                                                                                                                                                                                                             |
| `tuneDiffusionModel`        | `true`                          | `GROOT_TUNE_DIFFUSION_MODEL`        | Fine-tune the diffusion action head                                                                                                                                                                                                                                                                            |

Every value is parsed and bounded before it becomes an argument of Isaac-GR00T's `gr00t/experiment/launch_finetune.py`; a value that is not a whole number, a number in range or `true`/`false` fails the run with a message naming the field. `loraRank` above 0 and `numGpus` other than 1 are refused, and so are an unknown `modalityConfig` or `embodimentTag`, an `evalModalityKeys` that is not up to 16 plain action keys, and a fine-tune `baseModelPath` repository of another GR00T release. The launch Lambda holds every value it can see (asset metadata and the template) to these forms before the AWS Batch job is queued, with the same rules as the container, and the container checks again after it merges the asset's own `gr00t_config.json`. A refusal names the field, not the value. `dataConfig`, `videoBackend`, `loraAlpha`, `loraDropout`, `balanceDatasetWeights`, `balanceTrajectoryWeights`, `dataloaderPrefetchFactor` and `plots` are ignored with one log line each.

## Evaluation

The template "Evaluate a GR00T N1.7 checkpoint" (`gr00t-n1-7-evaluate-default`) runs Isaac-GR00T's open-loop evaluation (`gr00t/eval/open_loop_eval.py`): it replays recorded episodes of the asset's dataset against a checkpoint and reports the mean squared and mean absolute error between predicted and recorded actions. It runs offline, with no simulator or robot.

-   **Checkpoint folder** (`checkpointFolder`, blank by default) -- the newest `gr00tOutput_*` folder of the asset when blank. The model at the folder root is used, and the folder's `checkpoint-N` subfolders are not downloaded. When the root has no `config.json` (the run was interrupted before the final save), the `checkpoint-N` subfolders are downloaded and the highest is used. The checkpoint's `config.json` must name an N1.7 model (`model_type` `Gr00tN1d7`); a GR00T N1.5 checkpoint fails the run with a message that says GR00T N1.7 cannot load it and to fine-tune the dataset again on N1.7 (see [Upgrading from GR00T N1.5](#upgrading-from-gr00t-n15)).
-   **Trajectories to evaluate** (`evalTrajectories`, 5), **Steps per trajectory** (`evalSteps`, 200), **Execution horizon** (`executionHorizon`, 16: steps of each predicted action chunk executed before the policy is queried again, at most the modality configuration's action horizon). `evalStartTrajectory` (0) and `evalModalityKeys` (comma-separated action keys; the dataset's own by default) can be set in the configuration body. `evalModalityKeys` names at most 16 keys, each made of letters, digits, `_` and `.` (at most 64 characters) and each an action key of the dataset's `meta/modality.json`; any other value fails the run before the checkpoint download, with a message that names the field.
-   **Dataset statistics** -- the evaluation computes `meta/stats.json` in the job's copy of the dataset before the checkpoint download, as the fine-tune does in its own copy, so the default fine-tune then evaluate flow works on a dataset that ships no statistics. A dataset the statistics cannot be computed from fails the run at that point. For a tag upstream registers with relative actions (for example `oxe_droid_relative_eef_relative_joint`), `meta/relative_stats.json` is computed too, before the model loads.
-   The embodiment tag is the run's own (`embodimentTag`, `new_embodiment` unless the asset metadata or `gr00t_config.json` sets one) when the checkpoint holds a configuration for it. Otherwise a checkpoint this pipeline fine-tuned for one tag is evaluated with that tag, with a log line, so a checkpoint fine-tuned with a tag upstream registers (for example `oxe_droid_relative_eef_relative_joint`) evaluates with the default template. A checkpoint with neither fails before the model loads, with the tags to choose from. No `modalityConfig` is needed: the checkpoint carries its configuration.

The output folder `gr00tEval_N1.7-3B_evaljob_{TIMESTAMP}_{JOBID}/` holds `gr00tEvalMetrics.json` (`averageMse`, `perTrajectoryMse`, `averageMae`, `perTrajectoryMae`, `trajectoryIds`, `modelVersion` `N1.7`, the settings used and the fit-not-generalization caveat) and `plots/traj_{id}.jpeg`, one plot of predicted against recorded actions per trajectory.

## Output Format

```
gr00tOutput_N1.7-3B_trainingjob_20261228T101500_abc123/
  config.json, model-0000{1,2,3}-of-00003.safetensors, model.safetensors.index.json   # final model (about 12.6 GB)
  experiment_cfg/              # conf.yaml, config.yaml, dataset_statistics.json, final_model_config.json, final_processor_config.json
  processor/                   # embodiment_id.json, processor_config.json, statistics.json (what the policy loads)
  training_args.bin, wandb_config.json
  checkpoint-1000/             # an intermediate save: the model files, the processor files, experiment_cfg/,
  checkpoint-2000/             #   optimizer.pt, scheduler.pt, rng_state.pth, trainer_state.json (about 25.5 GB each)
```

Each `checkpoint-N` folder carries the optimizer state, so it is about twice the size of the final model; upstream keeps the newest five.

-   **Folder naming:** `gr00tOutput_N1.7-3B_trainingjob_{TIMESTAMP}_{JOBID}`, where TIMESTAMP is `YYYYMMDDTHHMMSS` (UTC) and JOBID is the first segment of the AWS Batch job ID, so the folders sort by time.
-   **Periodic upload:** while training runs, the output folder is synced every 5 minutes to the execution's staging prefix, which the workflow copies onto the asset only when the run succeeds. After an interrupted run the log names that prefix; copy the folder onto the asset to evaluate one of its checkpoints.
-   **Previous outputs preserved:** When the pipeline runs again, previous `gr00tOutput_*` folders in the asset are not deleted. They are only excluded from the local download.

## Model Cache and Image

-   **Model cache** -- `nvidia/GR00T-N1.7-3B` and `nvidia/Cosmos-Reason2-2B` restore from Amazon EFS, then from the S3 model cache bucket (prefix `gr00t-n1-7/hf_cache/`), then from Hugging Face, and are backed up to S3 after a successful run. `INVALIDATE_GROOT_MODELS` clears the N1.7 cache only. Start the first run on an empty cache alone: two first runs that download the models into the shared cache at the same time can collide, and one of them fails.
-   **Image** -- `backendPipelines/genAi/nvidia/gr00t/containerN1.7/`: the digest-pinned `nvidia/cuda` 12.8.1 cuDNN Ubuntu 24.04 base, Python 3.12 in a virtual environment, Isaac-GR00T cloned at a pinned commit of `main` without its simulation-benchmark submodules, and the image's Python packages from a hashed lock (torch 2.9.1 for CUDA 12.8, transformers 4.57.3, the prebuilt flash-attn 2.8.3 wheel). TensorRT, DeepSpeed and `datasets` are left out: open-loop evaluation and single-GPU fine-tuning do not use them. The build imports both entry points, checks the embodiment tags and modality configuration files VAMS names against the clone, and stops when Isaac-GR00T's dependency list at the commit differs from the locked copy. The container runs as the non-root user 10000.

## Upgrading from GR00T N1.5

VAMS v2.8.0 replaced the GR00T N1.5 fine-tuning pipeline (`app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B`, pipeline and workflow `nvidia-gr00t-finetune-n1-5-3b`) with GR00T N1.7 (`gr00tN1_7_3B`, `nvidia-gr00t-finetune-n1-7-3b`). Upstream Isaac-GR00T develops GR00T N1.7 only. To upgrade a deployment that ran GR00T N1.5:

1. **Change the configuration.** With `useNvidiaGr00t.enabled` true, a `gr00tN1_5_3B` block whose `enabled` is `true` fails deployment configuration validation (`cdk synth` and `cdk deploy`) with a message that names `gr00tN1_7_3B`. Set `gr00tN1_5_3B.enabled` to `false` or remove the block, and enable `gr00tN1_7_3B`. A disabled `gr00tN1_5_3B` block is accepted and ignored, and so is any `gr00tN1_5_3B` block while `useNvidiaGr00t.enabled` is `false`, so a v2.7 `config.json` keeps working. The N1.7 block takes the same keys (`enabled`, `autoRegisterWithVAMS`, `instanceTypes`, `maxVCpus`), and the shared keys of `useNvidiaGr00t` (the Hugging Face token, `useCodeBuild`, warm instances) stay as they are. Check two differences:
    - The token's Hugging Face account must accept the licence of the gated `nvidia/Cosmos-Reason2-2B` backbone (see [Prerequisites](#prerequisites)).
    - An `instanceTypes` list that names a type GR00T N1.7 cannot run on is refused (see the [GPU Selection](#approximate-run-times) tip); GR00T N1.5 only warned about a GPU of 24 GB or less.
2. **Let N1.5 runs finish.** The deploy deletes the N1.5 job queue and state machine, so a run still in flight gets no result. The retirement report in step 5 lists the unfinished runs of the N1.5 workflow and of every workflow with a step on the N1.5 pipeline.
3. **Deploy.** The deploy removes the N1.5 resources: its container image (with `useCodeBuild`, its Amazon ECR repository, images included, and its AWS CodeBuild project), AWS Batch compute environment, job queue and job definition, state machine and Lambda functions. It archives the built-in pipeline and workflow `nvidia-gr00t-finetune-n1-5-3b` under `GLOBAL` and deletes that workflow's triggers. The GR00T N1.7 resources, the model cache bucket and the Amazon EFS file system are not replaced; the N1.5 model cache under `gr00t/hf_cache/` stays in the bucket until you delete it.
4. **Fine-tune again on N1.7.** GR00T N1.7 cannot load a GR00T N1.5 checkpoint, so no checkpoint carries over: fine-tune each dataset again with the N1.7 pipeline. The N1.7 evaluation refuses an N1.5 checkpoint, and a blank **Checkpoint folder** on an asset that holds only N1.5 outputs picks one of them, so evaluate after the N1.7 fine-tune or name its folder. The `gr00tOutput_N1.5-3B_*` and `gr00tEval_N1.5-3B_*` folders stay in the assets untouched. A GR00T LeRobot v2.x dataset keeps working; name a `modalityConfig` (for example `so100`) or an embodiment tag N1.7 registers (see [Robot Description and Embodiment Tag](#robot-description-and-embodiment-tag)). The N1.5 `GROOT_*` asset metadata keys N1.7 has no counterpart for (`GROOT_DATA_CONFIG`, `GROOT_VIDEO_BACKEND`, `GROOT_LORA_ALPHA`, `GROOT_LORA_DROPOUT`) are ignored with one log line each, and `GROOT_LORA_RANK` above 0 is refused: N1.7 has no LoRA option.
5. **Re-point what named N1.5.** A workflow whose steps name the N1.5 pipeline fails at execute once the pipeline is archived. A trigger's default template on the N1.5 pipeline, a pipeline of your own that invokes the N1.5 Lambda function, and a role or user constraint on the N1.5 id stop working the same way. Run the read-only GR00T N1.5 retirement report of the [v2.7 to v2.8 migration](https://github.com/awslabs/visual-asset-management-system/blob/main/infra/deploymentDataMigration/v2.7_to_v2.8/upgrade/v2.7_to_v2.8_migration_README.md) before and after the deploy. It lists each of them with the N1.7 pipeline and template that replace it (`gr00t-finetune-default` becomes `gr00t-n1-7-finetune-default`, `gr00t-evaluate-default` becomes `gr00t-n1-7-evaluate-default`).

## Use Cases

-   **Robot Manipulation** -- Fine-tune for pick-and-place, insertion, pouring, and other manipulation tasks
-   **Custom Embodiments** -- Adapt the model to an SO-100/SO-101 or reBot arm with a built-in modality configuration
-   **Domain Adaptation** -- Specialize the model for specific environments (kitchen, warehouse, lab)
-   **Checkpoint Evaluation** -- Score a fine-tuned checkpoint against recorded episodes offline, before it runs on a robot
