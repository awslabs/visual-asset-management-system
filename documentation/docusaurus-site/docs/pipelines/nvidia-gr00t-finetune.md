# NVIDIA Gr00t Fine-Tuning Pipeline

The NVIDIA Gr00t fine-tuning pipeline fine-tunes an NVIDIA GR00T vision-language-action model for embodied AI and robotics on a robot demonstration dataset stored in a VAMS asset. It runs on GPU-accelerated AWS Batch instances, downloads the training data from the asset, and writes the model checkpoints back to the asset.

VAMS offers two models, each its own pipeline with its own image, compute environment and workflow:

-   **GR00T N1.7** (`nvidia/GR00T-N1.7-3B`, key `gr00tN1_7_3B`), the current model. Described first on this page.
-   **GR00T N1.5** (`nvidia/GR00T-N1.5-3B`, key `gr00tN1_5_3B`), deprecated. See [GR00T N1.5 (deprecated)](#gr00t-n15-deprecated).

:::warning[GR00T N1.5 is deprecated]
The GR00T N1.5 pipeline (`app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B`) is deprecated in VAMS v2.8.0 and is removed in the next feature release. Upstream Isaac-GR00T supports GR00T N1.7 only (N1.5 is a frozen previous-release branch), and the GR00T N1.5 weights are licensed for non-commercial research or evaluation use only. While N1.5 is enabled, `cdk synth` prints the warning `vams:gr00tN1_5_3BDeprecated`, and the N1.5 workflow and templates open with the deprecation. N1.5 deploys and runs as before until it is removed. Move to GR00T N1.7:

|                       | GR00T N1.5 (deprecated)                                                                                                            | GR00T N1.7                                                                                                                        |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Config key            | `modelsFinetune.gr00tN1_5_3B`                                                                                                      | `modelsFinetune.gr00tN1_7_3B`                                                                                                     |
| Pipeline and workflow | `nvidia-gr00t-finetune-n1-5-3b`                                                                                                    | `nvidia-gr00t-finetune-n1-7-3b`                                                                                                   |
| Weights licence       | NVIDIA License, non-commercial (research or evaluation only)                                                                       | NVIDIA Open Model License, commercial use allowed                                                                                 |
| Dataset               | GR00T LeRobot v2.1 with `meta/modality.json`                                                                                       | GR00T LeRobot v2.x with `meta/modality.json`; a LeRobot v3 dataset is refused, convert it first                                   |
| Robot description     | `dataConfig` (`so100_dualcam`, `fourier_gr1_arms_only`, `fourier_gr1_arms_waist`, `agibot_genie1_dualcam`, `oxe_droid_single_cam`) | `modalityConfig` (`so100`, `so101_mask`, `rebot_b601_dm`) with `new_embodiment`, or none for an embodiment tag upstream registers |
| Embodiment tag        | `new_embodiment`, `gr1`, `oxe_droid`, `agibot_genie1`                                                                              | The GR00T N1.7 tags, for example `new_embodiment`, `libero_sim`, `simpler_env_widowx`, `oxe_droid_relative_eef_relative_joint`    |
| Actions               | Absolute joint targets                                                                                                             | Relative end-effector or joint actions, as the modality configuration declares                                                    |
| LoRA                  | `loraRank` above 0                                                                                                                 | Not offered; `loraRank` above 0 is refused                                                                                        |
| Video backend         | `videoBackend` (`torchvision_av`)                                                                                                  | torchcodec; `videoBackend` is ignored                                                                                             |
| Hugging Face token    | Required                                                                                                                           | Required, and its account must have accepted the gated `nvidia/Cosmos-Reason2-2B` licence (the N1.7 backbone)                     |
| Instance types        | G6e (48 GB GPU)                                                                                                                    | G6e (48 GB GPU), or a P-family type with 40 GB or more                                                                            |
| Output folder         | `gr00tOutput_N1.5-3B_trainingjob_*`                                                                                                | `gr00tOutput_N1.7-3B_trainingjob_*`                                                                                               |
| Existing checkpoints  | Evaluate with the N1.5 pipeline                                                                                                    | An N1.5 checkpoint cannot be loaded by N1.7 (the N1.7 evaluation refuses it); fine-tune again on N1.7                             |

Both models can be enabled at once, so an asset can be fine-tuned on N1.7 while its N1.5 checkpoints are still evaluated. A blank `checkpointFolder` picks the last `gr00tOutput_*` folder by name, and `gr00tOutput_N1.7-3B_*` sorts after `gr00tOutput_N1.5-3B_*`: on an asset that holds both, an N1.7 evaluation finds its own newest checkpoint, but an N1.5 evaluation must name its folder in `checkpointFolder`. The N1.5 `GROOT_*` asset metadata keys that N1.7 has no counterpart for (`GROOT_DATA_CONFIG`, `GROOT_VIDEO_BACKEND`, `GROOT_LORA_ALPHA`, `GROOT_LORA_DROPOUT`) are ignored by an N1.7 run with one log line each, so an asset set up for N1.5 runs on N1.7 once it names a `modalityConfig`.
:::

## GR00T N1.7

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

The N1.7 pipeline shares the GR00T model cache bucket and Amazon EFS file system with the N1.5 pipeline and otherwise has its own resources. The container build options, architecture, configuration precedence (`gr00t_config.json`, then the template, then `GROOT_*` asset metadata, then the defaults), the handling of [assets stored inside the run asset](#assets-stored-inside-the-run-asset), periodic checkpoint upload and [model invalidation](#model-invalidation) work as described for GR00T N1.5 below.

### N1.7 Run Times

| Phase                          | Duration (g6e.4xlarge, 1 GPU)            | Notes                                                                                                            |
| ------------------------------ | ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Cold start (instance launch)   | 3-10 min                                 | Skipped if `useWarmInstances` is enabled                                                                         |
| Container image pull           | About 2 min, then about 1.5 min to start | The image is about 11.1 GB in Amazon ECR and 20.6 GB uncompressed                                                |
| Model download (first run)     | About 1.5 min                            | About 11.8 GB from Hugging Face (6.9 GB model, 4.9 GB backbone); later runs read the EFS cache                   |
| Training (200 steps, batch 32) | 10-15 min                                | About 0.9 s per step on one L40S, plus model load, dataset statistics and two checkpoint saves (`saveSteps` 100) |
| Checkpoint upload to S3        | About 3 min                              | 63.7 GB for that run: the final model (12.6 GB) and two checkpoints of 25.5 GB each, optimizer state included    |

:::tip[GPU selection for N1.7]
Isaac-GR00T's hardware recommendation for the default fine-tune (projector, diffusion model and VL layer norm tuned; language and vision backbones frozen) is one GPU with 40 GB of memory or more, with a peak under about 35 GB; tuning the language or vision backbone (`tuneLlm`, `tuneVisual`) needs 80 GB or more. Each AWS Batch job reserves one GPU. The default `instanceTypes` are `g6e.4xlarge` and `g6e.12xlarge` (48 GB NVIDIA L40S). Where G6e is not offered, list a P-family type: `p5.4xlarge` (1 H100, 80 GB) where offered, `p4de.24xlarge` (A100, 80 GB), or `p4d.24xlarge` (A100, 40 GB) for the default fine-tune only. The prebuilt flash-attn wheel needs an Ampere or newer GPU. Deployment configuration validation refuses an N1.7 `instanceTypes` list that names a type below that bar: the `g3`, `g4ad`, `g4dn`, `g5`, `g5g`, `g6`, `g6f`, `gr6`, `gr6f`, `p2`, `p3` and `p3dn` families (24 GB or less, or older than Ampere, such as the 32 GB V100 of `p3dn`).
:::

### N1.7 Prerequisites

:::warning[License Notice]
The `nvidia/GR00T-N1.7-3B` model and its `nvidia/Cosmos-Reason2-2B` backbone are licensed under the [NVIDIA Open Model License](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/), which allows commercial use. The model is Built on NVIDIA Cosmos. A redistribution of the model or of a derivative of it carries a copy of the license and the notice "Licensed by NVIDIA Corporation under the NVIDIA Open Model License". The Isaac-GR00T code the image runs is Apache-2.0. Refer to your legal team before enabling this pipeline. See the `NOTICE.md` file at the repository root for details.
:::

-   **Hugging Face account and token** -- as for GR00T N1.5 (see [Prerequisites](#prerequisites)): a Read access token, stored in AWS Secrets Manager and named with `huggingFaceTokenSecretArn` (recommended), or set as `huggingFaceToken` for a test deployment. Both models share the token keys of `app.pipelines.useNvidiaGr00t`.
-   **Accept the backbone licence** -- `nvidia/Cosmos-Reason2-2B` is a gated repository. Sign in to Hugging Face with the token's account and accept its licence on the model page, or the fine-tune fails when it loads the backbone:

    | Model                                                                       | Purpose                          | License                   | Gated |
    | --------------------------------------------------------------------------- | -------------------------------- | ------------------------- | ----- |
    | [nvidia/GR00T-N1.7-3B](https://huggingface.co/nvidia/GR00T-N1.7-3B)         | Base model for fine-tuning       | NVIDIA Open Model License | No    |
    | [nvidia/Cosmos-Reason2-2B](https://huggingface.co/nvidia/Cosmos-Reason2-2B) | VLM backbone the fine-tune loads | NVIDIA Open Model License | Yes   |

-   **GPU instance availability** -- see the GPU selection tip above. AWS GovCloud (US) and the AWS European Sovereign Cloud offer no type with a GPU of 40 GB or more in the default list, so deployment configuration validation refuses the shipped list there, as for N1.5.
-   **VPC and Amazon EFS** -- as for GR00T N1.5. The first run downloads both repositories from Hugging Face through the NAT gateway.

### N1.7 Configuration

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
                        "enabled": false,
                        "autoRegisterWithVAMS": true,
                        "instanceTypes": ["g6e.4xlarge", "g6e.12xlarge"],
                        "maxVCpus": 192
                    },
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

| Option                                             | Default                           | Description                                                                                                                                                                                                                                                                                           |
| -------------------------------------------------- | --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `modelsFinetune.gr00tN1_7_3B.enabled`              | `false`                           | Enable GR00T-N1.7-3B fine-tuning. A configuration written before v2.8.0 has no `gr00tN1_7_3B` block; it gets the block off.                                                                                                                                                                           |
| `modelsFinetune.gr00tN1_7_3B.autoRegisterWithVAMS` | `true`                            | Register the pipeline, workflow and templates with VAMS at deploy time.                                                                                                                                                                                                                               |
| `modelsFinetune.gr00tN1_7_3B.instanceTypes`        | `["g6e.4xlarge", "g6e.12xlarge"]` | EC2 GPU instance types of the N1.7 AWS Batch compute environment (BEST_FIT_PROGRESSIVE). Must be a non-empty array; validation refuses types below an Ampere-generation GPU with 40 GB (the families listed in the GPU selection tip) and checks the list against the GPU families the Region offers. |
| `modelsFinetune.gr00tN1_7_3B.maxVCpus`             | `192`                             | Maximum vCPUs of the N1.7 compute environment; must be greater than 0. A value below 96 is raised to 96.                                                                                                                                                                                              |

The other keys (`enabled`, `huggingFaceToken`, `huggingFaceTokenSecretArn`, `useCodeBuild`, `useWarmInstances`, `warmInstanceCount`) are shared by both models and are described under [Configuration](#configuration). With `useCodeBuild` on, the N1.7 image is built by its own AWS CodeBuild project; its name is the stack output whose key contains `Gr00tFinetuneN17CodeBuildProject`. A failed build does not fail the deployment, so read the build status before the first run.

### N1.7 Dataset

The N1.7 fine-tune reads a GR00T LeRobot v2.x dataset, the same family as N1.5: `meta/info.json` with `codebase_version` `v2.0` or `v2.1`, `meta/modality.json` (the state, action, video and annotation column mapping), `meta/episodes.jsonl`, `meta/tasks.jsonl`, `data/` and `videos/`. Isaac-GR00T's [`demo_data/cube_to_bowl_5`](https://github.com/NVIDIA/Isaac-GR00T/tree/main/demo_data/cube_to_bowl_5) (SO-101, 5 episodes, two cameras) is a small example that the `so100` modality configuration reads. The container checks the layout before any GPU work:

-   A dataset without `meta/info.json` or `meta/modality.json` fails the run with a message that names the missing file.
-   A LeRobot v3 dataset fails the run with a message that names Isaac-GR00T's `scripts/lerobot_conversion/convert_v3_to_v2.py`; convert the dataset with it and upload the result.
-   The loader writes `meta/stats.json` and `meta/relative_stats.json` into the run's local copy of the dataset, never into the asset. An evaluation computes them in its own copy too, so a dataset does not have to ship them.

### N1.7 Robot Description and Embodiment Tag

A run names the robot with one of two settings:

-   **`modalityConfig`** -- a built-in modality configuration, for a robot fine-tuned with the `new_embodiment` tag. Each name maps to a file of the image's own Isaac-GR00T clone; no Python file from the asset is ever run.

    | `modalityConfig` | Isaac-GR00T file                                              | Robot                                                               |
    | ---------------- | ------------------------------------------------------------- | ------------------------------------------------------------------- |
    | `so100`          | `examples/SO100/so100_config.py`                              | SO-100 / SO-101 arm, front and wrist cameras (the template default) |
    | `so101_mask`     | `examples/mask-guided-background-suppression/so101_config.py` | SO-101 arm with segmentation-mask videos for background suppression |
    | `rebot_b601_dm`  | `examples/rebot-arm-dm/rebot_config.py`                       | Seeed reBot Arm B601 DM, front and side cameras                     |

-   **`embodimentTag`** -- a GR00T N1.7 embodiment tag, by name or value, in any case (for example `NEW_EMBODIMENT` or `new_embodiment`). With `new_embodiment` a `modalityConfig` is required. A tag upstream registers a configuration for (`oxe_droid_relative_eef_relative_joint`, `libero_sim`, `simpler_env_widowx`, `simpler_env_google`, `unitree_g1_sonic`, `unitree_g1_full_body_with_waist_height_nav_cmd`, `robocasa_panda_omron`, `robocasa_gr1_tabletop`) runs with `modalityConfig` empty; naming a built-in configuration with such a tag fails the run. An N1.5 tag such as `gr1` fails the run before the GPU job is queued, with a message that points to `new_embodiment` and to this list.

A robot that none of the built-in configurations describes is not supported yet.

### N1.7 Training Parameters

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

Every value is parsed and bounded before it becomes an argument of Isaac-GR00T's `gr00t/experiment/launch_finetune.py`; a value that is not a whole number, a number in range or `true`/`false` fails the run with a message naming the field. `loraRank` above 0 and `numGpus` other than 1 are refused, and so are an unknown `modalityConfig` or `embodimentTag`: the launch Lambda refuses the values it can see (asset metadata and the template) before the AWS Batch job is queued, and the container checks again after it merges the asset's own `gr00t_config.json`. `dataConfig`, `videoBackend`, `loraAlpha`, `loraDropout`, `balanceDatasetWeights`, `balanceTrajectoryWeights`, `dataloaderPrefetchFactor` and `plots` are ignored with one log line each.

### N1.7 Evaluation

The template "Evaluate a GR00T N1.7 checkpoint" (`gr00t-n1-7-evaluate-default`) runs Isaac-GR00T's open-loop evaluation (`gr00t/eval/open_loop_eval.py`): it replays recorded episodes of the asset's dataset against a checkpoint and reports the mean squared and mean absolute error between predicted and recorded actions. It runs offline, with no simulator or robot.

-   **Checkpoint folder** (`checkpointFolder`, blank by default) -- the newest `gr00tOutput_*` folder of the asset when blank. The model at the folder root is used, or its highest `checkpoint-N` when the run was interrupted before the final save. The checkpoint's `config.json` must name an N1.7 model (`model_type` `Gr00tN1d7`); an N1.5 checkpoint fails the run with a message that names the N1.5 pipeline.
-   **Trajectories to evaluate** (`evalTrajectories`, 5), **Steps per trajectory** (`evalSteps`, 200), **Execution horizon** (`executionHorizon`, 16: steps of each predicted action chunk executed before the policy is queried again, at most the modality configuration's action horizon). `evalStartTrajectory` (0) and `evalModalityKeys` (comma-separated action keys; the dataset's own by default) can be set in the configuration body. `evalModalityKeys` names at most 16 keys, each made of letters, digits, `_` and `.` (at most 64 characters) and each an action key of the dataset's `meta/modality.json`; any other value fails the run before the checkpoint download, with a message that names the field.
-   **Dataset statistics** -- the evaluation computes `meta/stats.json` in the job's copy of the dataset before the checkpoint download, as the fine-tune does in its own copy, so the default fine-tune then evaluate flow works on a dataset that ships no statistics. A dataset the statistics cannot be computed from fails the run at that point. For a tag upstream registers with relative actions (for example `oxe_droid_relative_eef_relative_joint`), `meta/relative_stats.json` is computed too, before the model loads.
-   The embodiment tag is the run's own (`embodimentTag`, `new_embodiment` unless the asset metadata or `gr00t_config.json` sets one) when the checkpoint holds a configuration for it. Otherwise a checkpoint this pipeline fine-tuned for one tag is evaluated with that tag, with a log line, so a checkpoint fine-tuned with a tag upstream registers (for example `oxe_droid_relative_eef_relative_joint`) evaluates with the default template. A checkpoint with neither fails before the model loads, with the tags to choose from. No `modalityConfig` is needed: the checkpoint carries its configuration.

The output folder `gr00tEval_N1.7-3B_evaljob_{TIMESTAMP}_{JOBID}/` holds `gr00tEvalMetrics.json` (`averageMse`, `perTrajectoryMse`, `averageMae`, `perTrajectoryMae`, `trajectoryIds`, `modelVersion` `N1.7`, the settings used and the fit-not-generalization caveat) and `plots/traj_{id}.jpeg`, one plot of predicted against recorded actions per trajectory.

### N1.7 Output Format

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

The folder naming, the periodic upload to the execution's staging prefix and the preservation of earlier outputs are as for N1.5 (see [Output Format](#output-format)).

### N1.7 Model Cache and Image

-   **Model cache** -- `nvidia/GR00T-N1.7-3B` and `nvidia/Cosmos-Reason2-2B` restore from Amazon EFS, then from the S3 model cache bucket (prefix `gr00t-n1-7/hf_cache/`), then from Hugging Face, and are backed up to S3 after a successful run. The N1.5 pipeline keeps its own prefix (`gr00t/hf_cache/`) and EFS folder, so neither reads the other's cache as a hit. `INVALIDATE_GROOT_MODELS` clears the N1.7 cache only. Start the first run on an empty cache alone: two first runs that download the models into the shared cache at the same time can collide, and one of them fails.
-   **Image** -- `backendPipelines/genAi/nvidia/gr00t/containerN1.7/`: the digest-pinned `nvidia/cuda` 12.8.1 cuDNN Ubuntu 24.04 base, Python 3.12 in a virtual environment, Isaac-GR00T cloned at a pinned commit of `main` without its simulation-benchmark submodules, and the image's Python packages from a hashed lock (torch 2.9.1 for CUDA 12.8, transformers 4.57.3, the prebuilt flash-attn 2.8.3 wheel). TensorRT, DeepSpeed and `datasets` are left out: open-loop evaluation and single-GPU fine-tuning do not use them. The build imports both entry points, checks the embodiment tags and modality configuration files VAMS names against the clone, and stops when Isaac-GR00T's dependency list at the commit differs from the locked copy. The container runs as the non-root user 10000.

## GR00T N1.5 (deprecated)

:::warning[Deprecated]
Everything below describes the deprecated GR00T N1.5 pipeline. It is removed in the next feature release; see the migration table at the top of this page.
:::
The NVIDIA Gr00t fine-tuning pipeline enables fine-tuning of NVIDIA's GR00T-N1.5-3B foundation model for embodied AI and robotics applications. The pipeline runs on GPU-accelerated AWS Batch instances, downloads training data from VAMS assets, and produces model checkpoints that are stored back to the asset.

:::info[Gr00t N1.5 Model]
The deprecated N1.5 pipeline runs the **GR00T-N1.5-3B** model from NVIDIA's Isaac GR00T project. This 3B-parameter model is designed for robot manipulation tasks and supports both LoRA and full fine-tuning on user-provided datasets in LeRobot v2.1 format.
:::

### Overview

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

#### Approximate Run Times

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

### Container Build Options

VAMS supports two methods for building the Gr00t container:

#### CodeBuild (Recommended)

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

#### DockerImageAsset (Legacy)

When `useCodeBuild: false`, containers are built locally during CDK deployment using Docker and pushed to a CDK-managed ECR repository. This requires significant local resources and bandwidth.

### Architecture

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

#### Processing Stages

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

### Quick Start

Follow these steps to test the pipeline with an example dataset.

:::info[Dataset Format]
The GR00T fine-tuning pipeline requires training data in **LeRobot v2.1 format**. This is an open format used by the [LeRobot](https://github.com/huggingface/lerobot) robotics framework, consisting of `meta/` (metadata JSON files), `data/` (Parquet episode files with state/action data), and `videos/` (MP4 video episodes per camera). You can use any dataset that follows this structure — the examples below are just starting points. See the [LeRobot documentation](https://huggingface.co/docs/lerobot) for details on the format specification.
:::

#### 1. Download an example dataset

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

#### 2. Organize the asset folder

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

#### 3. Upload to VAMS

1. Create a new asset in any VAMS database
2. Upload the `dataset/` folder and all its contents to the asset, preserving the folder structure. The `meta/`, `data/`, and `videos/` directories should be nested inside `dataset/` at the asset root.

#### 4. Run the pipeline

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

#### 5. Quick smoke test (faster)

For a faster smoke test, edit the template configuration body on the execute screen to override these values:

```json
{
    "maxSteps": "500",
    "saveSteps": "250",
    "batchSize": "16"
}
```

This completes in approximately 10-20 minutes of training time (plus instance startup).

#### 6. Expected output

A new folder appears in the asset after successful completion:

```
gr00tOutput_N1.5-3B_trainingjob_20260412T143022_abc123/
  checkpoint-250/
  checkpoint-500/
```

#### 7. Optional: test config override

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

#### Expected timelines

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

### Prerequisites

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

### Configuration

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

### Asset Structure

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

#### Dataset Location

By default, the pipeline looks for training data in a `dataset/` subfolder within the asset. The dataset must be in **LeRobot v2.1 format** (containing `meta/`, `data/`, and `videos/` directories). This can be overridden:

-   **`gr00t_config.json`:** Set `"datasetPath": "my-custom-folder"` (Priority 1)
-   **Template configuration body:** Set `"datasetPath": "my-custom-folder"` (Priority 2)
-   **Asset metadata:** Set the `GROOT_DATASET_PATH` key (Priority 3)

#### Assets Stored Inside the Run Asset

An asset can be stored inside the S3 location of another asset (for example assets synced from folders of one bucket, or an asset registered on a folder of an existing bucket). A run on the outer asset downloads only the outer asset's own files: the files of every asset stored inside it are left out of the dataset download, of the checkpoint discovery and of the checkpoint download, whatever the role of the user who started the run. VAMS lists those assets in the run's input manifest (`assetNestedLocations`), and the container reads that list from the manifest, never from the pipeline definition.

-   A `datasetPath` that names a folder of an asset stored inside the run asset (set in the template, in the asset metadata or in `gr00t_config.json`) fails the run with a message, before training starts. The default `dataset` folder counts too when another asset holds it. Run the pipeline on that asset instead, or move the dataset into the run asset.
-   An evaluation never picks a `gr00tOutput_*` folder that another asset holds as the newest checkpoint, and a `checkpointFolder` that names a folder another asset holds fails the run. A `checkpointFolder` must be a plain folder path within the asset (no URI scheme, backslash, absolute path, control character, `.`, `..` or empty segment, encoded `%2e`, `%2f` or `%5c`, and at most 1,024 bytes). It does not have to start with `gr00tOutput_`, so a checkpoint you placed in the asset yourself can be evaluated.
-   The run needs the list. While the asset location index is not ready, when its read fails, or when more than 2,000 assets are stored inside the run asset, the run fails before its GPU job starts with a message that names these causes. After an upgrade from a release without the index, run the `assetLocationIndex` migration step before starting a GR00T run.
-   The container logs only how many locations it left out and, if its check of the downloaded files finds one that belongs to another asset, how many files it removed before it stops the run. It never logs a file name of another asset.
-   Each pattern the container hands to `aws s3 sync` is checked for every downloaded file, so a run on an asset with very many files and nested assets spends extra time in the download step (about 10 seconds per 2,000 files for 2,000 stored locations on one core).

#### gr00t_config.json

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

### Training Parameters

All training parameters can be set via `gr00t_config.json` (Priority 1), the template configuration body (Priority 2), or asset metadata (Priority 3). If not specified anywhere, built-in defaults are used.

| Parameter            | Default                | Asset Metadata Key           | Description                                                                                                                                                                                                                                                                                                                         |
| -------------------- | ---------------------- | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `datasetPath`        | `dataset`              | `GROOT_DATASET_PATH`         | Path to the dataset folder within the asset                                                                                                                                                                                                                                                                                         |
| `dataConfig`         | `so100_dualcam`        | `GROOT_DATA_CONFIG`          | Data config name for modality mapping. Options: `so100_dualcam`, `fourier_gr1_arms_only`, `fourier_gr1_arms_waist`, `agibot_genie1_dualcam`, `oxe_droid_single_cam`                                                                                                                                                                 |
| `baseModelPath`      | `nvidia/GR00T-N1.5-3B` | `GROOT_BASE_MODEL_PATH`      | HuggingFace model to fine-tune. Can point to a previously fine-tuned checkpoint                                                                                                                                                                                                                                                     |
| `maxSteps`           | `6000`                 | `GROOT_MAX_STEPS`            | Total training steps                                                                                                                                                                                                                                                                                                                |
| `batchSize`          | `32`                   | `GROOT_BATCH_SIZE`           | Batch size per GPU                                                                                                                                                                                                                                                                                                                  |
| `learningRate`       | `1e-4`                 | `GROOT_LEARNING_RATE`        | Learning rate                                                                                                                                                                                                                                                                                                                       |
| `weightDecay`        | `1e-5`                 | `GROOT_WEIGHT_DECAY`         | Weight decay for regularization                                                                                                                                                                                                                                                                                                     |
| `warmupRatio`        | `0.05`                 | `GROOT_WARMUP_RATIO`         | Fraction of training steps for warmup                                                                                                                                                                                                                                                                                               |
| `saveSteps`          | `2000`                 | `GROOT_SAVE_STEPS`           | Save checkpoint every N steps                                                                                                                                                                                                                                                                                                       |
| `numGpus`            | `1`                    | `GROOT_NUM_GPUS`             | Number of training processes. Each job reserves one GPU and sees only that GPU, so concurrent jobs on a multi-GPU instance never share one. Any other value is refused when the run starts with `numGpus must be 1: each fine-tune job uses 1 GPU` ([#1840](https://github.com/awslabs/visual-asset-management-system/issues/1840)) |
| `loraRank`           | `0` (disabled)         | `GROOT_LORA_RANK`            | LoRA rank. Set > 0 to enable LoRA fine-tuning (e.g., 32 or 64)                                                                                                                                                                                                                                                                      |
| `loraAlpha`          | `16`                   | `GROOT_LORA_ALPHA`           | LoRA alpha scaling factor                                                                                                                                                                                                                                                                                                           |
| `loraDropout`        | `0.1`                  | `GROOT_LORA_DROPOUT`         | LoRA dropout rate                                                                                                                                                                                                                                                                                                                   |
| `tuneLlm`            | `false`                | `GROOT_TUNE_LLM`             | Fine-tune the LLM backbone                                                                                                                                                                                                                                                                                                          |
| `tuneVisual`         | `false`                | `GROOT_TUNE_VISUAL`          | Fine-tune the vision tower                                                                                                                                                                                                                                                                                                          |
| `tuneProjector`      | `true`                 | `GROOT_TUNE_PROJECTOR`       | Fine-tune the action head projector                                                                                                                                                                                                                                                                                                 |
| `tuneDiffusionModel` | `true`                 | `GROOT_TUNE_DIFFUSION_MODEL` | Fine-tune the action head diffusion model (DiT)                                                                                                                                                                                                                                                                                     |
| `embodimentTag`      | `new_embodiment`       | `GROOT_EMBODIMENT_TAG`       | Embodiment type tag for the dataset                                                                                                                                                                                                                                                                                                 |
| `videoBackend`       | `torchvision_av`       | `GROOT_VIDEO_BACKEND`        | Video loading backend                                                                                                                                                                                                                                                                                                               |

#### Model Invalidation

To force re-download of the base model from HuggingFace (clearing both EFS and S3 caches), set `INVALIDATE_GROOT_MODELS` to `"true"` in the template configuration body the run uses.

### Fine-Tuning Modes

#### LoRA Fine-Tuning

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

#### Full Fine-Tuning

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

#### Selective Component Tuning

You can selectively enable fine-tuning for specific model components:

| Component        | Parameter            | Description                                    |
| ---------------- | -------------------- | ---------------------------------------------- |
| LLM backbone     | `tuneLlm`            | Language model backbone                        |
| Vision tower     | `tuneVisual`         | Visual feature extraction                      |
| Action projector | `tuneProjector`      | Maps LLM features to action space              |
| Diffusion model  | `tuneDiffusionModel` | Flow-matching diffusion head for action output |

By default, only the action head components (`tuneProjector` and `tuneDiffusionModel`) are fine-tuned. This provides a good balance of training speed and task adaptation.

### Output Format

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

### Supported Data Configs

The `dataConfig` parameter selects a predefined modality mapping that tells the model how to interpret the dataset's state, action, and video channels:

| Data Config              | Robot Platform    | Cameras       | Description                                |
| ------------------------ | ----------------- | ------------- | ------------------------------------------ |
| `so100_dualcam`          | SO-100            | Front + Wrist | Standard dual-camera setup (default)       |
| `fourier_gr1_arms_only`  | Fourier GR-1      | --            | Arms-only control                          |
| `fourier_gr1_arms_waist` | Fourier GR-1      | --            | Arms + waist control                       |
| `agibot_genie1_dualcam`  | AgiBOT Genie 1    | Dual camera   | Dual-camera robot platform                 |
| `oxe_droid_single_cam`   | Open X-Embodiment | Single camera | Single-camera setup from OXE DROID dataset |

:::note[Custom Data Configs]
If your dataset uses a non-standard modality mapping, include a `meta/modality.json` file in your dataset directory. The modality file defines the state/action dimensions and video channel mappings for your specific robot configuration.
:::

### Use Cases

-   **Robot Manipulation** -- Fine-tune for pick-and-place, insertion, pouring, and other manipulation tasks
-   **Custom Embodiments** -- Adapt the model to new robot hardware configurations
-   **Domain Adaptation** -- Specialize the model for specific environments (kitchen, warehouse, lab)
-   **LoRA Experimentation** -- Quickly iterate on task-specific adaptations with minimal compute
-   **Multi-Dataset Training** -- Combine multiple datasets for broader skill coverage
