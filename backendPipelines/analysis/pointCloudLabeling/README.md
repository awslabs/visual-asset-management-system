# Point Cloud Labeling Pipeline

Detects objects in one point cloud (`.e57`, `.las`, `.laz`, `.ply`) with a 3D detection model and writes the
labeled 3D boxes beside the source file as `<file>.detections.json`, with the detection count and the classes
found as attributes on the source file. The run is one AWS Batch GPU job per file.

This folder holds the Lambda functions and the `vamsSchema` records. The container entry point lives in
`container/`, and the CDK construct in `infra/lib/nestedStacks/pipelines/analysis/pointCloudLabeling/`.

## Measured figures

Measured on a test deployment in `us-east-1` with plumbing-test weights. They are not guarantees.

-   Image build with AWS CodeBuild on `BUILD_GENERAL1_XLARGE`: 32.5 minutes. Compressed image in Amazon ECR: 5,352,128,479 bytes.
-   First run on a cold GPU instance, 170,000-point PLY file: 7.5 minutes end to end. About 12 seconds of that is time in the container.
-   GPU spike on an NVIDIA A10G: 0.35 seconds and 528 MiB of peak GPU memory for 1,000,000 synthetic points. This was a spike, not a pipeline run.
-   Warm run time and the download and inference split inside a job are not measured.

The [pipeline page](../../../documentation/docusaurus-site/docs/pipelines/point-cloud-labeling.md) lists the stack versions.

## Layout

| Path                                              | Role                                                                                                                                                                                                                                                                          |
| ------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `lambda/vamsExecutePointCloudLabelingPipeline.py` | Called by the workflow with a task token. Captures the token first, resolves the manifest, checks the input (one file, exact extension, size limit), validates the run options and the weights setting, then invokes `openPipeline`. Every refusal reaches `SendTaskFailure`. |
| `lambda/openPipeline.py`                          | Applies the exact extension gate, starts the state machine, and registers the state machine log, the sub-execution and the Batch container log.                                                                                                                               |
| `lambda/constructPipeline.py`                     | Builds the container definition from the event and the deployer's environment.                                                                                                                                                                                                |
| `lambda/pipelineEnd.py`                           | Closes the run and reports task success or failure to the workflow.                                                                                                                                                                                                           |
| `lambda/pclLaunchOptions.py`                      | The run option allow-list and ranges, the deployer's weights entry and the size limit. Used by `vamsExecute` and `constructPipeline`.                                                                                                                                         |
| `lambda/tests/`                                   | Unit tests (`test_pcl_*.py`).                                                                                                                                                                                                                                                 |
| `vamsSchema/`                                     | The pipeline, workflow and template records registered at deploy time.                                                                                                                                                                                                        |

## Run options

The template `point-cloud-labeling` renders these options. A key outside this list is refused.

| Option             | Default          | Range                         |
| ------------------ | ---------------- | ----------------------------- |
| `architecture`     | `fcaf3d_scannet` | `fcaf3d_scannet`              |
| `confidence`       | 0.5              | 0 to 1                        |
| `coordFrame`       | `z-up`           | `z-up`, `y-up`, `x-up`, `ros` |
| `downsampleVoxelM` | 0.02             | 0 (off) or 0.01 to 1.0        |
| `maxPoints`        | 20,000,000       | 1,000,000 to 50,000,000       |
| `useColor`         | true             | true or false                 |
| `useIntensity`     | false            | true or false                 |

Weights are never a run option. They come from the deployer's Lambda environment.

## Lambda environment set by the deployment

| Variable                                                                                                                                                                    | Used by                            | Meaning                                                                                                  |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `PCL_WEIGHTS_JSON`                                                                                                                                                          | `vamsExecute`, `constructPipeline` | `{"<architecture>": {"bucket", "key", "sha256", "versionId"}}`, and `{}` when no weights are configured. |
| `PCL_ALLOW_NONCOMMERCIAL`                                                                                                                                                   | `vamsExecute`, `constructPipeline` | `true` when the deployer opted in to the published research checkpoints.                                 |
| `PCL_MAX_INPUT_BYTES`                                                                                                                                                       | `vamsExecute`, `constructPipeline` | Input size limit in bytes.                                                                               |
| `OPEN_PIPELINE_FUNCTION_NAME`                                                                                                                                               | `vamsExecute`                      | Function to invoke.                                                                                      |
| `STATE_MACHINE_ARN`, `ALLOWED_INPUT_FILEEXTENSIONS`                                                                                                                         | `openPipeline`                     | State machine and the comma-separated extension allow list.                                              |
| `ORCHESTRATION_BUS_NAME`, `STATE_MACHINE_LOG_GROUP_NAME`, `STATE_MACHINE_LOG_GROUP_ARN`, `BATCH_JOB_LOG_GROUP_NAME`, `BATCH_JOB_LOG_GROUP_ARN`, `BATCH_JOB_DEFINITION_NAME` | `openPipeline`                     | Sub-process and log registration.                                                                        |

## Container definition

`constructPipeline` returns the Batch command `["python", "-m", "vams_pointcloud_labeling", "<definition JSON>"]`.
The definition carries `definitionVersion`, `jobName`, `assetId`, `databaseId`, `workflowExecutionId`,
`pipelineExecutionId`, one stage of type `POINT_CLOUD_LABELING` (`inputFile` with `versionId` when the launch
has one, `outputFiles`, `outputMetadata`, `outputResults`, `temporaryFiles`), `inputAsset`
(`relativePath`, `assetRootS3Key`, `assetRootBucket`), `bucketRegions`, `options` (segmentation is always
`false`), `weights` (or `null` under the non-commercial opt-in), `allowNonCommercial`, `maxInputFileBytes` and
the metadata and configuration locations and the task token. It also carries `viewerTiles`
(`bucketName`, `objectDir`), the input file's folder `{databaseId}/{file key}/preview/PointCloudLabels/` in the
auxiliary bucket, resolved by `pclLaunchOptions.viewer_tiles_location` from the manifest's per-file
`auxPreviewS3Path` (the pipeline registers `auxPreviewPipelineSuffix` `/PointCloudLabels`); the key is absent
when the launch has no usable location, and then no tiles are written. The key and the `viewerTiles` option are
additive, so `definitionVersion` stays `1`.

## Viewer tiles

`container/src/vams_pointcloud_labeling/viewer_tiles.py` writes a thinned copy of the input (an overview of at
most 1,000,000 points and detail tiles of at most 500,000 that hold the rest of the sample, so no point is in two tiles and `tiledPoints` (all tiles, overview included) is at most 5,000,000, float32 local
coordinates and a float64 `origin`) and an `index.json` last, after the sidecar and the attributes. It reads the
file once in chunks with a seeded sample, so memory is the sample plus one chunk on either route. A failure is
logged and recorded in `results/viewer-tiles-not-written.json` (never the status file); it never fails the run. The `VIEWER_TILES` template tag
(`viewerTiles` option, default on) turns it off. The folder is bound to the run's input (`{databaseId}/{input key}/preview/PointCloudLabels/`, checked in `pclLaunchOptions.viewer_tiles_location` and again in the container); the job role may only put and abort multipart uploads under
`*/preview/PointCloudLabels/*` in the auxiliary bucket. The format is in the docs page.

## Tiled scans: progress and early refusal

A LAS, LAZ or E57 file above the 16 GB memory budget is processed in tiles, and its run time follows the
tile count, which follows the area covered, not the point count. `container/src/vams_pointcloud_labeling/tiles.py`
wraps the upstream tile planner and the VAMS backend's `detect` call:

-   The log gets `Tile plan: <n> tiles.` once the plan is known, then `Tile progress: <done> of <n> tiles done, <s> s elapsed.`
    (every tile for a plan of up to 50 tiles, otherwise at most one line a minute). No line holds a path.
-   The time limit is the job definition's attempt duration, passed as `PCL_ATTEMPT_TIMEOUT_SECONDS` by the CDK
    construct. Without it nothing is refused for length.
-   The plan is refused before any tile when it needs more than 1 second per tile of the time left. After tile 6
    the mean time of tiles 2 onward is projected over the tiles left, and the run is refused when that exceeds the
    time left (limit, less elapsed, less 300 s). The check repeats after every tile.
-   The refusal is exit 18 (`TilePlanTooLongError`): the file name, the tile count and what to do (crop or split the scan).
-   Exit 143 reports that the job most likely reached its time limit.

## Tests

```bash
cd backendPipelines/analysis/pointCloudLabeling/lambda
python -m pytest tests -q
```
