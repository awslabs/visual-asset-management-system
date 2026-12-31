---
sidebar_label: Migrating from Cosmos 2.x to Cosmos 3
title: Migrating from NVIDIA Cosmos 2.x to Cosmos 3
---

# Migrating from NVIDIA Cosmos 2.x to Cosmos 3

The NVIDIA Cosmos Predict 2.5, Cosmos Transfer 2.5 and Cosmos Reason 2 pipelines are deprecated in VAMS v2.8.0, and their removal is planned for v2.9.0. NVIDIA has moved the upstream Cosmos-Predict2.5, Cosmos-Transfer2.5 and Cosmos-Reason2 code to limited maintenance and points users to Cosmos 3. In v2.8.0, with `app.pipelines.useNvidiaCosmos.enabled` set to `true`, the deprecated pipelines still deploy and run as before; `cdk synth` and `cdk deploy` print one warning per enabled key, and the [Configuration Builder](../deployment/config-builder.mdx) shows the same warning.

This page maps each deprecated pipeline to its [NVIDIA Cosmos 3](nvidia-cosmos-3.md) replacement and lists what a user or an operator changes.

:::info[Who needs this]
Deployments that enable any key under `app.pipelines.useNvidiaCosmos.modelsPredict`, `modelsTransfer` or `modelsReason`, and anyone whose workflows, upload triggers, scripts or role constraints name the pipeline or built-in workflow ids `nvidia-cosmos-predict2-*`, `nvidia-cosmos-transfer2-edge-2b` or `nvidia-cosmos-reason2-*` (each built-in workflow has its pipeline's id). With `useNvidiaCosmos` off, v2.8.0 deploys none of these pipelines: the update removes a Transfer or Reason pipeline that an earlier release deployed from its model flag alone, and VAMS archives the pipelines and workflows it registered for them. Workflows, upload triggers and role constraints built on those pipelines keep naming them and stop working, so re-point them to the Cosmos 3 replacements in the [pipeline map](#pipeline-map), or set `useNvidiaCosmos.enabled` to `true` before the deploy.
:::

## Pipeline map

| Deprecated pipeline (configuration key)                                      | Cosmos 3 replacement (configuration key, template)                                                                                            | GPUs per job and default instance                                   | What changes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ---------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `nvidia-cosmos-predict2-text2world-2b` (`modelsPredict.text2world2B_v2`)     | `nvidia-cosmos3-edge`, Text-to-Video (`modelsOmni.edge4B`), or `nvidia-cosmos3-nano`, Text-to-Video (`modelsOmni.nano16B`)                    | Edge: 1 (g5.4xlarge or g6e.2xlarge); Nano: 4 (g6e.12xlarge)         | Predict 2.5 writes `cosmos-predict2-text2world-{timestamp}.mp4` at 1280x720, 16 fps and 61 frames (about 4 seconds). Cosmos 3 writes `cosmos3-{variant}-{timestamp}.mp4` at 24 fps: 832x480 and 121 frames by default on Edge, 1280x720 and 93 frames on Nano. The prompt key is `COSMOS3_PROMPT` (or the template's **Prompt** field) instead of `COSMOS_PREDICT_PROMPT`.                                                                                                                              |
| `nvidia-cosmos-predict2-text2world-14b` (`modelsPredict.text2world14B_v2`)   | `nvidia-cosmos3-nano`, Text-to-Video (`modelsOmni.nano16B`), or `nvidia-cosmos3-super` (`modelsOmni.super64B`)                                | Nano: 4 (g6e.12xlarge); Super: 8 (p5.48xlarge)                      | As above; Super writes 1280x720 and 189 frames.                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `nvidia-cosmos-predict2-video2world-2b` (`modelsPredict.video2world2B_v2`)   | Image input: `nvidia-cosmos3-edge`, Image-to-Video (`modelsOmni.edge4B`). Video input: `nvidia-cosmos3-nano`, Video-to-Video (`nano16B`)      | Edge: 1 (g5.4xlarge or g6e.2xlarge); Nano: 4 (g6e.12xlarge)         | Predict 2.5 writes `{input stem}_CosmosPredictV2Video2World_{timestamp}.mp4` (1280x720, 16 fps, 61 frames) and takes `.mov` video. Cosmos 3 writes `{input stem}_Cosmos3_{variant}_{timestamp}.mp4`, and Video-to-Video reads `.mp4` and `.mov`: a `.mov` is converted to `.mp4` before generation; convert an `.avi` source to `.mp4` first. The image and video templates take one input file, so they run from a workflow whose `inputFileArity` is `one` (see [Upload triggers](#upload-triggers)). |
| `nvidia-cosmos-predict2-video2world-14b` (`modelsPredict.video2world14B_v2`) | `nvidia-cosmos3-nano`, Video-to-Video or Image-to-Video (`modelsOmni.nano16B`), or `nvidia-cosmos3-super-image2video` (`superImage2Video64B`) | Nano: 4 (g6e.12xlarge); Super: 8 (p5.48xlarge)                      | As above.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `nvidia-cosmos-transfer2-edge-2b` (`modelsTransfer.transfer2B`)              | `nvidia-cosmos3-nano`, Control-Signal Transfer (`modelsOmni.nano16B`), or the same template on `nvidia-cosmos3-super`                         | Nano: 4 (g6e.12xlarge); the Transfer 2.5 pipeline uses g6e.48xlarge | Transfer 2.5 writes `{input stem}_CosmosTransfer_{control type}_{timestamp}.mp4`. Cosmos 3 takes controls `edge`, `blur`, `depth`, `seg` and `wsm`, set with `COSMOS3_CONTROL_TYPE`, and a pre-computed control video with `COSMOS3_CONTROL_PATH`. The template reads `.mp4` and `.mov` sources: a `.mov` is converted to `.mp4` before generation; convert an `.avi` source to `.mp4` first. The control video the model computed is written beside the result.                                        |
| `nvidia-cosmos-reason2-2b` (`modelsReason.reason2B`)                         | `nvidia-cosmos3-edge-reason` (`modelsOmni.edgeReason4B`), or the Reasoning template of `nvidia-cosmos3-edge`                                  | Edge: 1 (g5.4xlarge or g6e.2xlarge)                                 | Same output file, `{input stem}_CosmosReason_{YYYYMMDD-HHMMSS}.json`, with the same keys and an added `reasoning` key when the model writes a reasoning block. `model` is `nvidia/Cosmos3-Edge` and `modelSize` `4B`. `systemPrompt` is empty, because Cosmos 3 is given no system prompt (Reason 2 wrote `You are a helpful assistant.`). Images are accepted as well as videos, and a `.mov` video is converted to `.mp4` before the run. `COSMOS_REASON_PROMPT` metadata keeps working.              |
| `nvidia-cosmos-reason2-8b` (`modelsReason.reason8B`)                         | `nvidia-cosmos3-nano-reason` (`modelsOmni.nanoReason16B`), or the Reasoning template of `nvidia-cosmos3-nano`                                 | Nano: 4 (g6e.12xlarge)                                              | As above, with `model` `nvidia/Cosmos3-Nano` and `modelSize` `16B`.                                                                                                                                                                                                                                                                                                                                                                                                                                     |

AWS Batch picks among the listed instance types; on the test deployments every Edge job ran on g5.4xlarge (one A10G).

The Cosmos 3 checkpoints are released under the [OpenMDW-1.1](https://openmdw.ai/license/1-1/) license, and none of the Edge or Nano checkpoints is gated on Hugging Face. A Hugging Face token is still required by the Cosmos 3 pipeline configuration.

## Steps

1. **Enable the replacement.** Set `app.pipelines.useNvidiaCosmos3.enabled` to `true`, enable the replacement key from the table, and give the Cosmos 3 block its own Hugging Face token source (`huggingFaceTokenSecretArn` is recommended). Cosmos 3 requires `app.useGlobalVpc.enabled`, as the Cosmos 2.x pipelines do. Deploy.
2. **Check the image build.** With `useCodeBuild: true`, a deploy can finish before the Cosmos 3 container image is built. Read the build status from the `Cosmos3CodeBuildProject` stack output before the first run (see [CodeBuild](nvidia-cosmos-3.md#codebuild-optional)).
3. **Move prompts.** Generation runs read `COSMOS3_PROMPT` (asset metadata for text modes; file, then asset metadata for input-file modes). Reasoning runs read `COSMOS3_PROMPT` and then `COSMOS_REASON_PROMPT`, so Cosmos Reason metadata needs no change.
4. **Update workflows that name a deprecated pipeline.** A custom workflow whose step names `nvidia-cosmos-predict2-*`, `nvidia-cosmos-transfer2-edge-2b` or `nvidia-cosmos-reason2-*` keeps running until the pipeline is removed. Replace the step with the Cosmos 3 pipeline and select its template on the step.
5. **Move upload triggers** (see below).
6. **Update role constraints** that allow a deprecated pipeline id, so the same users can run its replacement.
7. **Disable the deprecated key** and deploy again once nothing uses it. Wait for running Cosmos jobs to finish first: an AWS Batch compute environment cannot be updated while a job runs on it.

## Upload triggers

A deprecated Predict Video2World, Transfer or Reason pipeline could run from its own built-in workflow's file-upload trigger, with the uploaded file as its input.

-   **Reasoning:** enable `edgeReason4B` or `nanoReason16B`. Their built-in workflows take one input file and their default template is Reasoning, so setting `autoTriggerOnFileExtensionsUpload` to any value turns on an upload trigger that reasons on each uploaded video or image.
-   **Image-to-video, video-to-video and control-signal transfer:** the built-in Nano, Super and Edge workflows take no input file, because their default templates generate from text. Create a workflow that contains the pipeline with `inputFileArity` `one`, then give it a file-upload trigger whose `defaultTemplateIds` selects the template, for example:

    ```bash
    vamscli workflow trigger set -d <workflow database> -w <workflow id> \
        --input-file-filters '{"allow": ["*.mp4", "*.mov"], "exclude": []}' \
        --default-template-ids '{"GLOBAL:nvidia-cosmos3-nano": "cosmos3-nano-video2video"}' --enable
    ```

    The uploaded file is the run's input, and the template's own settings fall back to the file's and the asset's metadata.

## After v2.9.0

The deprecated pipelines are planned for removal in v2.9.0. From then on an enabled Cosmos 2.x key stops the deployment with a message naming its replacement, and the update guide will list a migration step that reports the workflows, triggers, role constraints and running executions that still name a removed pipeline.

## Related pages

-   [NVIDIA Cosmos 3](nvidia-cosmos-3.md)
-   [NVIDIA Cosmos Predict](nvidia-cosmos-predict.md)
-   [NVIDIA Cosmos Transfer](nvidia-cosmos-transfer.md)
-   [NVIDIA Cosmos Reason](nvidia-cosmos-reason.md)
-   [Configuration reference](../deployment/configuration-reference.md)
