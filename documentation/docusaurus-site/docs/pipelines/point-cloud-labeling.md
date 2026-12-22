# Point Cloud Labeling Pipeline

The Point Cloud Labeling pipeline detects objects in a point cloud (`.e57`, `.las`, `.laz` or `.ply`) with a 3D detection model and writes the result beside the source file as a detections sidecar, `<file name>.detections.json`. The sidecar holds labeled 3D boxes, each with a class name and a confidence score. The pipeline also records the detection count and the classes it found as attributes on the source file. It runs as an AWS Batch job on one GPU per file and never changes the source file.

The detector is the open-source [sample-point-cloud-object-detection-on-aws](https://github.com/aws-samples/sample-point-cloud-object-detection-on-aws) project (MIT-0), built into the container image from a pinned commit. A VAMS entry point in the same image imports the project as a library and supplies its own detection backend, so the project's source is used unmodified.

:::warning[VAMS ships no model weights]
The pipeline needs a weights file. VAMS does not include one and does not download one by default. You supply a weights file that you own, stored in Amazon S3, and name it in `config.json`. See [Supplying Weights](#supplying-weights). A run with no weights configured fails before any GPU instance starts, with a message that names the two remedies.
:::

:::info[Training runs outside VAMS]
VAMS runs detection only. It does not train models. [Point Cloud Labeling: Training Weights](point-cloud-labeling-training.md) describes how to train a weights file from a dataset licensed for commercial use, in your own AWS account, outside VAMS.
:::

## What It Does

| Input                                                      | Result                                                                                                                                      |
| :--------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------ |
| One `.e57`, `.las`, `.laz` or `.ply` file                  | `<file name>.detections.json` is written beside it, and `pcl_*` attributes are written on the source file                                   |
| A file with no detections above the confidence threshold   | The sidecar is written with an empty detection list and `pcl_status` is `empty`                                                             |
| A file name that contains `.previewFile.`                  | The run is refused. That suffix is reserved for previews, and VAMS deletes the base file's existing previews when a file with it is written |
| A file over the configured size limit, or any other format | The run is refused before any GPU instance starts                                                                                           |

The pipeline labels objects with 3D boxes only. It does not segment points, and it does not edit or move the point cloud.

:::note[Detections are proposals]
Every detection in a sidecar has `"status": "proposed"` and `"origin": "model"`. The sidecar is a data contract for readers and later editors. VAMS does not ship an editor for it.
:::

## Prerequisites

-   `app.useGlobalVpc.enabled` is `true`. The pipeline's compute runs in the private subnets with a NAT gateway, and `getConfig()` fails with a message naming the key when the VPC is off.
-   An Amazon EC2 on-demand quota for G and VT instance vCPUs in the deployment Region that covers the instance types you list in `instanceTypes`. See [Quotas](../additional/quotas.md).
-   A weights file in the format described in [Supplying Weights](#supplying-weights), unless you enable the non-commercial opt-in.
-   `useCodeBuild: true` in the commercial and AWS GovCloud (US) partitions, so that AWS CodeBuild builds the container image. See [Partitions](#partitions).

## Configuration

Enable the pipeline in `infra/config/config.json`:

```json
{
    "app": {
        "useGlobalVpc": { "enabled": true },
        "pipelines": {
            "usePointCloudLabeling": {
                "enabled": true,
                "useCodeBuild": true,
                "autoRegisterWithVAMS": true,
                "autoRegisterAutoTriggerOnFileUpload": false,
                "weights": {
                    "existingBucketName": "",
                    "models": {
                        "fcaf3d_scannet": {
                            "key": "weights/model.pth",
                            "sha256": "<64 lowercase hex characters>",
                            "versionId": ""
                        }
                    }
                }
            }
        }
    }
}
```

| Option                                                  | Default                                                                                                | Description                                                                                                                                                                                                                                                  |
| :------------------------------------------------------ | :----------------------------------------------------------------------------------------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `enabled`                                               | `false`                                                                                                | Deploy the Point Cloud Labeling pipeline. Requires `app.useGlobalVpc.enabled`. With an external VPC (`optionalExternalVpcId`), `optionalExternalPrivateSubnetIds` is also required.                                                                          |
| `useCodeBuild`                                          | `true` (`false` in the EU Sovereign template)                                                          | Build the container image with AWS CodeBuild and Amazon ECR instead of local Docker. Supported in the commercial and AWS GovCloud (US) partitions only.                                                                                                      |
| `autoRegisterWithVAMS`                                  | `true`                                                                                                 | Register the pipeline, workflow and template in the global VAMS database during deployment.                                                                                                                                                                  |
| `autoRegisterAutoTriggerOnFileUpload`                   | `false`                                                                                                | Arm the file-upload trigger. See [Upload Trigger](#upload-trigger). Needs `autoRegisterWithVAMS`; a warning is printed when it is `true` without it.                                                                                                         |
| `instanceTypes`                                         | `["g6e.xlarge", "g6e.2xlarge", "g6e.4xlarge", "g5.2xlarge", "g5.4xlarge", "g6.2xlarge", "g6.4xlarge"]` | EC2 GPU instance types the compute environment may use. Each known type must carry exactly one GPU and more registered memory than the job requests (28,000 MiB). A multi-GPU or too-small known type fails configuration; an unknown type prints a warning. |
| `maxVCpus`                                              | `192`                                                                                                  | Upper bound on the vCPUs of the compute environment. An integer from 4 to 1,024. Lower it to bound spend.                                                                                                                                                    |
| `maxInputFileBytes`                                     | `17179869184` (16 GiB)                                                                                 | Largest input file the pipeline accepts, in bytes. An integer from 1 GiB to 100 GiB.                                                                                                                                                                         |
| `weights.existingBucketName`                            | `""`                                                                                                   | An existing Amazon S3 bucket that holds your weights. When empty, the stack creates a private weights bucket.                                                                                                                                                |
| `weights.models.fcaf3d_scannet.key`                     | `""`                                                                                                   | Amazon S3 key of the weights file. No leading `/`, no `..` segment, no `://`, no control characters, no `*`, `?` or `$`, at most 1,024 characters.                                                                                                           |
| `weights.models.fcaf3d_scannet.sha256`                  | `""`                                                                                                   | Lowercase hex SHA-256 of the weights file. Required together with `key`; both are set or both are empty.                                                                                                                                                     |
| `weights.models.fcaf3d_scannet.versionId`               | `""`                                                                                                   | Optional Amazon S3 object version of the weights file. When set, the job reads that version.                                                                                                                                                                 |
| `pretrainedCheckpoints.allowNonCommercial`              | `false`                                                                                                | Opt in to non-commercial pretrained checkpoints. See [Optional Non-Commercial Pretrained Checkpoints](#optional-non-commercial-pretrained-checkpoints).                                                                                                      |
| `pretrainedCheckpoints.acceptNonCommercialLicenseTerms` | `false`                                                                                                | Acknowledge the checkpoints' non-commercial terms. Required when `allowNonCommercial` is `true`; `getConfig()` fails without it.                                                                                                                             |

Enabling the pipeline with no weights key and the opt-in off prints a warning and does not fail the deployment. The failure appears when a run starts. The warning is stronger when the upload trigger is armed, because every upload would start a GPU job that fails.

The block is backfilled when it is missing from an existing `config.json`. `weights.models` accepts only the architecture names the pipeline supports (`fcaf3d_scannet`); any other key fails configuration.

## Supplying Weights

The pipeline supports one architecture, `fcaf3d_scannet` (FCAF3D). A weights entry for it points at a file you own. A trained file can have any set of class names: the pipeline reads the class names and the class count from the file and builds the detection head to match.

### Weights File Format

The file is the `model.pth` that the upstream project's trainer exports: a PyTorch `state_dict` plus `meta.dataset_meta.classes` (the class names) and `meta.base_model`, holding tensors and plain containers only. Two kinds of file do not load:

-   An `epoch_*.pth` checkpoint. It pickles training state that the safe loader refuses.
-   A file whose class list is missing or whose layers do not match the model built from it.

The job loads weights with PyTorch's weights-only mode forced on. It checks the file for anything beyond tensors and plain containers before it loads it, and it never unpickles arbitrary objects. The job passes the loader only a local path, never a URL.

### Upload the File

Only you write to the weights bucket, with your own credentials. No VAMS role holds a write or delete permission on it.

```bash
sha256sum model.pth
aws s3 cp model.pth s3://<weights-bucket>/weights/model.pth
```

Put the key and the SHA-256 in `weights.models.fcaf3d_scannet`, then deploy. If the bucket is versioned, copy the object's `VersionId` into `versionId` to pin the exact file.

When `weights.existingBucketName` is empty, the pipeline's nested stack creates the bucket. It is private, versioned, TLS-only, blocks public access, uses the deployment's customer managed key when one is configured, and is retained when the stack is deleted. When you name an existing bucket, the job role receives read access to the configured keys in that bucket and nothing else. The job role has no permission on any key other than the deployment's, so the weights objects must be encrypted with SSE-S3 or with the deployment's customer managed key. An object encrypted with a different AWS KMS key cannot be read, and the run fails when the container downloads the weights.

### Integrity

The container verifies the SHA-256 of the downloaded file against the configured value before it loads anything, and deletes the file on a mismatch. The sidecar and the `pcl_weightsSha256` attribute record the SHA-256 that was used, so every detection traces back to one weights file.

## Optional Non-Commercial Pretrained Checkpoints

:::warning[Non-commercial terms]
Pretrained OpenMMLab checkpoints were trained on ScanNet, S3DIS, nuScenes and KITTI. The terms of those datasets restrict the checkpoints to non-commercial use. VAMS does not include them and does not download them unless you opt in. Opt in only when your use is permitted by those terms.
:::

When no weights entry exists for the architecture and the opt-in is on, the job lets the upstream project fetch its pinned, checksum-verified checkpoint at run time over the NAT route. The class names are the 18 ScanNet class names. The sidecar records the weights origin as `pretrained-optin`.

To opt in, set both keys. The second key records that you accept the terms:

```json
{
    "app": {
        "pipelines": {
            "usePointCloudLabeling": {
                "pretrainedCheckpoints": {
                    "allowNonCommercial": true,
                    "acceptNonCommercialLicenseTerms": true
                }
            }
        }
    }
}
```

`allowNonCommercial` without `acceptNonCommercialLicenseTerms` fails configuration. `acceptNonCommercialLicenseTerms` without `allowNonCommercial` prints a warning.

If your environment forbids run-time internet egress, stage the same checkpoint file in your weights bucket and configure it as ordinary weights. The run then reads it from Amazon S3 and verifies its SHA-256 like any other weights file.

## Run Options

The default template, `point-cloud-labeling`, shows these options in the execute form. Your deployment administrator chooses the weights; the form chooses only how a run uses them.

| Option                  | Key                  | Default          | Allowed values                | Description                                                                                                                                                                   |
| :---------------------- | :------------------- | :--------------- | :---------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Detection architecture  | `ARCHITECTURE`       | `fcaf3d_scannet` | `fcaf3d_scannet`              | Selects the weights entry the run uses. It never carries a path or key.                                                                                                       |
| Confidence threshold    | `CONFIDENCE`         | `0.5`            | 0 to 1                        | Detections below this score are dropped.                                                                                                                                      |
| Source coordinate frame | `COORD_FRAME`        | `z-up`           | `z-up`, `y-up`, `x-up`, `ros` | The up axis of the file's coordinates. The sidecar records the frame and the transform applied.                                                                               |
| Downsample voxel size   | `DOWNSAMPLE_VOXEL_M` | `0.02`           | 0, or 0.01 to 1.0 (metres)    | Voxel size used to reduce the cloud before detection. `0` turns downsampling off. Boxes stay in the file's own metric coordinates.                                            |
| Maximum points to load  | `MAX_POINTS`         | `20000000`       | 1,000,000 to 50,000,000       | Cap on the points read from a file that fits in memory. Larger LAS, LAZ and E57 files are processed in tiles and the cap does not apply. The sidecar records which route ran. |
| Use colour              | `USE_COLOR`          | `true`           | `true`, `false`               | Feed RGB to the model when the file has it.                                                                                                                                   |
| Use intensity           | `USE_INTENSITY`      | `false`          | `true`, `false`               | Feed the intensity channel to the model when the file has it.                                                                                                                 |
| Write viewer tiles      | `VIEWER_TILES`       | `true`           | `true`, `false`               | After the sidecar is written, also write a thinned copy of the cloud for the viewer. See [Viewer Tiles](#viewer-tiles).                                                       |

The ranges are enforced twice, in the `vamsExecute` function before any AWS Batch call and again in the container, and unknown keys are refused. The template form carries no minimum or maximum, so a value outside a range fails the run with a message that names the option.

## Viewer Tiles

After the sidecar and the attributes are written, the container also writes a thinned copy of the input cloud, in tiles a web viewer can stream, to the auxiliary bucket. The Point Cloud Labels viewer draws these points under the boxes. The tiles are written for each input file into its own preview folder:

```
{databaseId}/{file key}/preview/PointCloudLabels/index.json
{databaseId}/{file key}/preview/PointCloudLabels/overview.bin
{databaseId}/{file key}/preview/PointCloudLabels/detail_0000.bin ...
```

The pipeline registers the folder name through `auxPreviewPipelineSuffix` (`/PointCloudLabels`), which is how the run learns where to write. Moving, copying or deleting the file acts on the file's whole auxiliary prefix, `{databaseId}/{file key}/preview/`, so the tiles follow the file like the other viewer data, whatever the suffix.

-   **Tile files.** Little-endian 32-bit floats, interleaved, with no header. A point is 3 values (`xyz`), 6 (`xyzrgb`, colour 0 to 1) or 7 (`xyzrgbi`, intensity 0 to 1). Intensity is written only together with colour.
-   **Local coordinates.** The `xyz` in a tile is the world coordinate minus the index's `origin`, which is the floor of the cloud's minimum in whole metres, kept in 64-bit floats. A 32-bit float resolves only a few centimetres at the size of a UTM coordinate, so the origin keeps the points exact. Sidecar boxes stay in world coordinates, so a viewer subtracts `origin` before it draws them.
-   **`index.json`.** `schemaVersion` `1`, `generator`, `pipelineExecutionId`, `sourceVersionId`, `totalPoints`, `tiledPoints`, `thinned`, `pointFormat`, `origin`, `boundsMin`, `boundsMax` (world coordinates) and `tiles`, each with `tileId`, `level`, `file` (a bare file name), `pointCount` and its bounds. It is written last, so a reader that follows the index never meets a half-written run, and tiles left from an older run are not named.
-   **Levels.** `overview.bin` (level 0) holds at most 1,000,000 points. A cloud of more points also gets detail tiles (level 1) of at most 500,000 points each. The detail tiles hold the rest of the sample, made by splitting it at the middle of its longest axis, so no point is in two tiles and the overview plus the detail tiles are the whole sample. A cloud of at most 1,000,000 points gets the overview alone. `tiledPoints` is the sum of the points of all tiles, the overview included, and is at most 5,000,000.
-   **Thinning.** The step reads the file once, in chunks of 2,000,000 points, and keeps a seeded uniform sample of at most 5,000,000 points. Two runs on one file write the same tiles. `thinned` is `true` when the tiles hold fewer points than the file.
-   **Memory and size.** The step holds the sample and one chunk, whatever the size of the file, so a scan that is processed in tiles by the detector is thinned in the same single pass. At the 5,000,000 point cap the files total about 137 MB. Measured on a synthetic 46,500,000-point cloud with colour and intensity: 6.2 seconds for the sampling and packing, 816 MB peak memory, 9 tiles (the overview and 8 detail tiles). The time to decode a LAS, LAZ or E57 file comes on top and was not measured on a live run. The step stops at the earlier of 30 minutes and the job's remaining time less 5 minutes.
-   **Best effort.** A failure in this step never fails the labeling run and never removes the sidecar. The container logs a warning and writes a note, `viewer-tiles-not-written.json`, to the run's results folder, where it is listed among the run's output results (every object under the results folder is recorded as a row of the execution). It does not write `execution.status.json`, which would record the run as failed. Without an index, the viewer shows the boxes alone.
-   **PLY files.** A PLY file has no chunked reader, so it is read whole, up to the `MAX_POINTS` cap, as the labeling run reads it. `totalPoints` is the count that read returned, so for a PLY file with more points than the cap `thinned` can read `false`, and the time budget cannot interrupt that single read. LAS, LAZ and E57 files are read in chunks.
-   **Re-runs.** Each re-run writes the same keys again and keeps the earlier tile objects as noncurrent versions, with no expiry for viewer data. A re-run that writes fewer tiles leaves detail files from the earlier run that the new index does not name; the viewer reads only the files the index names.
-   **Folder bound to the input.** The tiles go only to this run's own input file folder, `{databaseId}/{input key}/preview/PointCloudLabels/`, where the input key is the file's full key in its asset bucket. The launch builds the folder from the manifest and refuses a manifest that names another file's folder, another database's folder, or a folder that only contains the key. The container checks the same relation again before it writes. An input that is not a file of its own asset, such as the output of an earlier workflow step in the run bucket, gets no tiles, and the run still succeeds.
-   **Turn it off.** Set `VIEWER_TILES` to `false` in the template. The container then writes nothing, and deletes the input before its first upload.

### Viewing the boxes

To see the boxes on the point cloud, open the file and choose Point Cloud Labels Viewer in the viewer selector; see [File Viewers](../concepts/viewers.md#point-cloud-labels-viewer). A file that was labeled before viewer tiles existed shows its boxes without points until it is labeled again.

## Output Name and Location

The suffix `.detections.json` is appended to the whole input file name: `/survey/north/scan.laz` becomes `/survey/north/scan.laz.detections.json`, and `scan.e57` in the same folder becomes `scan.e57.detections.json`, so two files that share a stem do not collide. The sidecar is written into the same asset and the same folder, and the pipeline sets no output path extension, so it is not moved into a run subfolder.

The attributes are written to the source file with the update mode, so attributes from other pipelines on the same file are kept. The sidecar's name is always the source file's path plus `.detections.json`; no attribute stores a path, so a moved or copied file cannot carry a stale pointer.

The name `.pointlabels.*` is reserved for a later per-point label file. No name the pipeline writes contains `.previewFile.`.

## Detections Sidecar

The sidecar is a JSON document with `"kind": "pointcloud-detections"` and a `schemaVersion`. The sections are:

| Section      | Content                                                                                                                                                                 |
| :----------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `producer`   | The pipeline name and version, the upstream project and its pinned commit, the workflow execution id, the completion time and `origin` (`pipeline`)                     |
| `source`     | The asset-relative path, the Amazon S3 `versionId` that was read, the size, the SHA-256, the format and the point count                                                 |
| `model`      | The backend, the architecture, the weights SHA-256, version, size and origin (`operator` or `pretrained-optin`), where the class list came from, and the box convention |
| `options`    | The confidence threshold, the colour and intensity switches, `segmentation` (always `false`) and the device                                                             |
| `frame`      | The source frame, the transform applied (`none` for `z-up`), the 3 by 3 matrix, its determinant and the direction it applies                                            |
| `sampling`   | The ingest mode (`whole` or `streaming`), the point cap and whether it applied, the voxel size and whether it applied, and the coordinate space the detections refer to |
| `bounds`     | The minimum and maximum of the cloud in the model frame                                                                                                                 |
| `detections` | One entry per detection                                                                                                                                                 |
| `artifacts`  | References to other outputs. `pointLabels` is `null`                                                                                                                    |
| `extensions` | Reserved for third parties                                                                                                                                              |

A detection looks like this:

```json
{
    "id": "det_0001",
    "label": "chair",
    "labelIndex": 5,
    "confidence": 0.8731,
    "bbox_obb": { "center": [0, 0, 0], "size": [0, 0, 0], "heading": 0 },
    "bbox_aabb": { "min": [0, 0, 0], "max": [0, 0, 0] },
    "origin": "model",
    "status": "proposed"
}
```

-   `bbox_obb` is the box as a centre, a size and a heading: the centre, the size along the box axes and the heading in radians about the Z axis. `bbox_aabb` is the axis-aligned box as a minimum and a maximum, not a centre and a size.
-   `bbox_obb.center` is the middle of the box on all three axes. The sidecar records the box convention under `model.boxConvention`: `centerOrigin` is `gravity`, `sizeOrder` gives the size along x, y and z, and `verifiedFields` lists the fields checked against the model on a GPU. The `fcaf3d_scannet` model predicts boxes with no rotation, so `heading` is `0` and its direction is not in `verifiedFields`; `verified` stays `false` until every field is. The boxes stay aligned with the file's X and Y axes, so a scan whose walls run along those axes gives tighter boxes and more detections than the same scan turned by an angle.
-   The pipeline starts each tile from a fixed sampling seed, so two runs on the same file with the same weights and settings pick the same points for the model.
-   `source.path` is the asset-relative path. A container-local path is never written to the sidecar.
-   Labels pass a pattern that bounds what the pipeline writes: letters, digits, spaces, `_`, `.` and `-`, up to 64 characters. A class name outside the pattern is written as `class_<index>`, and the original appears in `labelRaw`.
-   `pointsBefore` and `pointsAfter` under `sampling` are filled when the pipeline can obtain them and are `null` otherwise. The tiled route reports the tile count only.
-   Boxes are in the model frame. For `z-up` there is no transform, and the boxes are in the file's own coordinates. The pipeline keeps coordinates as 64-bit floats, subtracts a whole-metre origin from each tile before the cast to 32-bit floats for the model, and adds that origin back to each box centre, so a file with very large coordinate values, such as a UTM-referenced scan, keeps its precision. A PLY file that stores its coordinates as 32-bit floats holds only what that type can resolve at those values.
-   A reader ignores fields it does not know, at any depth. A writer that loads and rewrites a sidecar preserves unknown fields, never reuses a detection id, sets `producer.origin` to `user` and records its edit under `extensions`. A new optional field raises the minor version of `schemaVersion`; a removed or retyped field raises the major version. Keys that start with `x-` and everything under `extensions` belong to third parties.

## Attributes

The pipeline writes these file attributes on the source file. All values are strings.

| Attribute             | Example                          | Description                                      |
| :-------------------- | :------------------------------- | :----------------------------------------------- |
| `pcl_detectionCount`  | `14`                             | Number of detections                             |
| `pcl_classes`         | `chair,table,sofa`               | Sorted class names that passed the label pattern |
| `pcl_classCounts`     | `{"chair":6,"table":5,"sofa":3}` | Detections per class                             |
| `pcl_minConfidence`   | `0.5`                            | The confidence threshold of the run              |
| `pcl_architecture`    | `fcaf3d_scannet`                 | The architecture the run used                    |
| `pcl_weightsSha256`   | 64 hex characters                | SHA-256 of the weights file                      |
| `pcl_sourceVersionId` | An Amazon S3 version id          | The version of the source file that was read     |
| `pcl_runAt`           | An ISO timestamp                 | When the run finished                            |
| `pcl_status`          | `ok` or `empty`                  | `empty` when the run found no detections         |

Treat attribute values as untrusted text in any application that displays them.

## Running Again

A new run on the same file overwrites the sidecar in place as a new version of the same key. The name derives from the source, so any reader finds the sidecar without a lookup, and Amazon S3 versioning keeps the earlier runs. Run again with a different confidence threshold or options to compare.

:::warning[A re-run replaces edits]
A re-run writes a new version of the sidecar even when someone edited the previous version. No guard refuses the overwrite. The earlier version stays available in the file's version history.
:::

## Sidecar Lifecycle

After ingest, the sidecar is an ordinary asset file with no link to the source file other than its name. VAMS manages only `.previewFile.` companions, so each operation on the source treats the sidecar as independent:

| Operation on the source file | Effect on the sidecar and the attributes                                  |
| :--------------------------- | :------------------------------------------------------------------------ |
| Upload a new version         | The sidecar stays and describes the earlier version. The attributes stay. |
| Archive                      | The sidecar stays live and listed.                                        |
| Move or rename               | The source and its attributes move. The sidecar stays at the old path.    |
| Copy                         | The source and its attributes copy. The sidecar is not copied.            |
| Delete                       | The source is deleted. The sidecar remains.                               |
| Delete the sidecar           | Allowed. The attributes on the source stay.                               |

A reader decides whether a sidecar is current in this order:

1. The source file is missing at `source.path`: the sidecar is orphaned.
2. The current version id equals `source.versionId`: the sidecar is current.
3. The version ids differ: the sidecar is possibly stale. Show "source changed since this run; run again". Unarchive and revert create a new version with identical bytes, so a reader that can hash the file compares it with `source.sha256`.

`pcl_sourceVersionId` lets a file list make the same check without opening the sidecar. A reader never silently edits possibly stale boxes against new geometry.

## Upload Trigger

The workflow ships with a file-upload trigger for `.e57`, `.las`, `.laz` and `.ply` files, disabled. `autoRegisterAutoTriggerOnFileUpload: true` arms it. The trigger excludes `*.detections.json`, `*.detections.preview.html`, `*.pointlabels.*` and `*.previewFile.*`, and VAMS never starts a workflow on a file that the same workflow wrote, so the pipeline's own output does not start another run.

Before you arm it:

-   Configure weights, so that an upload does not start a GPU job that fails.
-   Size `maxVCpus` for a burst of uploads, because every uploaded point cloud starts one GPU job.
-   Scope the trigger to a database. A GLOBAL trigger fires for every database.

No guard skips a file that already has a sidecar for the same source version, so every upload starts a run, including a re-upload of identical bytes.

## Architecture

```mermaid
flowchart LR
    subgraph Workflow["AWS Step Functions Workflow"]
        VE[vamsExecute Lambda]
        OP[openPipeline Lambda]
        CP[constructPipeline Lambda]
        PE[pipelineEnd Lambda]
    end

    subgraph Batch["AWS Batch - GPU"]
        PCL[Point Cloud Labeling<br/>one GPU per file]
    end

    S3In[(Asset Bucket<br/>Point cloud)]
    S3W[(Weights Bucket<br/>model.pth)]
    S3Out[(Asset Bucket<br/>Sidecar + attributes)]

    VE --> OP
    OP --> CP
    CP --> PCL
    S3In --> PCL
    S3W --> PCL
    PCL --> S3Out
    PCL --> PE
```

### Processing Flow

1. `vamsExecute` captures the task token first, so a later failure reaches the workflow before any GPU starts. It then resolves the manifest, checks that one file was selected, checks the extension, the file name and the size, validates the run options, and checks that weights exist for the architecture or that the opt-in is on. It forwards the Regions of the input and output buckets and starts `openPipeline`.
2. `openPipeline` checks the extension again, starts the pipeline's state machine and registers the state machine log, the sub-execution and the container log for the execution log view.
3. `constructPipeline` builds the container definition from the event and from the deployer's settings, which carry the weights entry and the opt-in switch. The weights bucket and key never come from a run option.
4. AWS Batch runs the job on one GPU with 4 vCPU and 28,000 MiB of memory. The container checks that the GPU runtime is available, checks the size of the input and the free disk, downloads the input at the version the run was launched on while it computes the SHA-256, downloads the weights and verifies their SHA-256, reads the class names from the file and runs detection.
5. The container writes the sidecar and the attributes under the run's output paths and reports success or the named failure on the task token. `pipelineEnd` finishes the workflow execution, and VAMS copies the sidecar into the asset and applies the attributes.

The job reads the asset bucket and writes only under the run's `output/` folders and the viewer tile folders of the auxiliary bucket, and a failure after files landed is recorded in `results/execution.status.json`.

## Limits and Sizing

| Limit              | Value                                                                                                                                                                                                |
| :----------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Input file formats | `.e57`, `.las`, `.laz`, `.ply`                                                                                                                                                                       |
| Input file size    | `maxInputFileBytes`, 16 GiB by default and at most 100 GiB, refused before the download                                                                                                              |
| Job resources      | One GPU, 4 vCPU and 28,000 MiB of memory per job                                                                                                                                                     |
| GPU instance types | One-GPU instances only: NVIDIA L40S (`g6e`), A10G (`g5`) and L4 (`g6`) by default. The 16 GB `g4dn` family is not in the default list, because the model may not fit in 16 GB of GPU memory          |
| Point cap          | `MAX_POINTS`, at most 50,000,000 points, on the in-memory route. Streaming scenes ignore the cap, and the sidecar records which route ran                                                            |
| PLY files          | A PLY file above the 16 GB memory budget is refused. LAS, LAZ and E57 files above it are processed in tiles. Convert a large PLY file to LAS, LAZ or E57                                             |
| Tiled scans        | The run time of a tiled scan follows the number of tiles, which follows the area the scan covers, not its point count. A scan that cannot finish in the attempt's 2 hours is refused early (exit 18) |
| Run time           | An AWS Batch attempt is limited to 2 hours. The state machine, which counts the time a job waits in the AWS Batch queue, ends after 3 hours, and the workflow task after 4 hours                     |
| CPU                | No CPU path ships. The container requires CUDA and fails fast without it                                                                                                                             |

AWS Batch cannot request GPU memory, so the `instanceTypes` list is the only control over which GPU a job lands on.

### Measured Figures

These figures were measured on a test deployment in the `us-east-1` Region with `useCodeBuild: true`, a global VPC and a plumbing-test weights file. They show the order of magnitude to plan for. They are not performance guarantees, and they say nothing about detection quality.

| Figure                           | Measured value                                                                                       | Notes                                                                                                                   |
| :------------------------------- | :--------------------------------------------------------------------------------------------------- | :---------------------------------------------------------------------------------------------------------------------- |
| Image build                      | 32.5 minutes                                                                                         | One AWS CodeBuild build on the `BUILD_GENERAL1_XLARGE` compute type                                                     |
| Image size                       | 5,352,128,479 bytes (about 5.0 GiB), compressed                                                      | As stored in Amazon ECR                                                                                                 |
| First run on a cold GPU instance | 7.5 minutes, from the start of the execution to its end                                              | A 170,000-point PLY file. Includes the cold start of the GPU instance                                                   |
| Time in the container            | About 12 seconds in both succeeded jobs, from the container's first log line to the success callback | The same 170,000-point PLY file. About 11.5 seconds pass before the model finishes loading and about 0.5 seconds follow |
| GPU spike                        | 0.35 seconds and 528 MiB of peak GPU memory for 1,000,000 synthetic points on an NVIDIA A10G         | A stand-alone spike on a test instance, not a pipeline run                                                              |

Both succeeded jobs waited about 5 minutes and about 7 minutes (298 and 434 seconds) in the AWS Batch queue for a GPU instance to start, so these figures include no warm run. The warm run time, the split of the container time between the download and the inference, and the GPU instance type that served each job are not measured. The container image holds these stack versions: PyTorch 2.13.0 with CUDA 12.9 (`2.13.0+cu129`), MMEngine 0.10.7, MMCV 2.1.0, MMDetection 3.2.0, MMDetection3D 1.4.0 and MinkowskiEngine 0.5.4.

## Failed and Refused Runs

A refused file or a failed run ends the VAMS execution as failed, with the reason as the error text. The container reports the failure with the name `Pipeline Failure` and a cause that starts with `[exit <code>]`, because AWS Step Functions rejects a failure whose name is long. The container exits with one of these codes, which also appear in the container log:

| Exit code | Meaning                                                                                       | Action                                                                                                                                  |
| :-------- | :-------------------------------------------------------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------- |
| 10        | No usable weights: none configured for the architecture and the opt-in is off                 | Configure a weights entry, or enable the opt-in                                                                                         |
| 11        | The weights are not loadable as plain weights, or weights-only loading is not enforced        | Export `model.pth` as the trainer writes it                                                                                             |
| 12        | The GPU runtime is unavailable                                                                | Check the instance types and the image build                                                                                            |
| 13        | The file content does not match its extension                                                 | Re-export the point cloud in the format its extension names                                                                             |
| 14        | The input is too large: file size, free disk, or a PLY file above the memory budget           | Use a smaller file, convert a large PLY file to LAS, LAZ or E57, or ask the administrator to raise `maxInputFileBytes` within its limit |
| 15        | Out of memory                                                                                 | Increase `DOWNSAMPLE_VOXEL_M` or lower `MAX_POINTS`                                                                                     |
| 16        | The SHA-256 of the weights file does not match the configured value                           | Correct `sha256` in the config, or upload the right file                                                                                |
| 17        | The class list is missing from the weights file, or the weights do not fit the detection head | Re-export the weights from the trainer                                                                                                  |
| 18        | A tiled scan covers too much area to finish in the time the job has left                      | Crop or split the scan, or lower its extent                                                                                             |
| 143       | The job was stopped (SIGTERM), most likely because it reached its 2-hour time limit           | Run the pipeline again, or crop or split a scan that covers a large area                                                                |
| 1         | Any other error. The failure text names the exception class                                   | Read the container log                                                                                                                  |

### Messages You See

A run that is refused before any GPU starts ends as failed with the error name `PointCloudLabelingRefused` and a message for the person who launched it. A refusal starts no AWS Batch job and incurs no GPU cost. These cases were reproduced on a test deployment.

| Case                                                      | What you see                                                                                                                                                                         | Fix                                                                 |
| :-------------------------------------------------------- | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------ |
| An input with an extension other than the four listed     | The workflow does not start. The execute API refuses the file because of the workflow's input-file filters                                                                           | Use a `.e57`, `.las`, `.laz` or `.ply` file                         |
| No weights configured and the opt-in is off               | `No detection weights are configured for architecture 'fcaf3d_scannet', so the run was not started.` The message then names both remedies: set a weights entry, or enable the opt-in | Ask your deployment administrator to configure weights              |
| A weights, path or location key in the template body      | `The run option '<key>' is not allowed. Weights, paths and locations are set by the deployment administrator, not by a run.`                                                         | Remove the key. Weights come only from the deployment configuration |
| A run option outside its range, such as `CONFIDENCE` of 2 | `confidence must be a number from 0 to 1, not 2.`                                                                                                                                    | Use a value inside the range in [Run Options](#run-options)         |
| An input over the size limit                              | `The input file is <size> bytes, which is over this deployment's limit of <limit> bytes. Ask your deployment administrator to raise maxInputFileBytes, or use a smaller file.`       | Use a smaller file, or raise `maxInputFileBytes`                    |

Two failures happen inside the container, after a GPU instance starts. Both end the execution as failed with `Pipeline Failure` and a cause that starts with the exit code:

-   **Wrong SHA-256 (`[exit 16]`).** The SHA-256 of the weights file in Amazon S3 differs from the `sha256` in the configuration. The container stops before it loads the file.
-   **Content does not match the extension (`[exit 13]`).** The file is not valid in the format its extension names, for example a text file renamed to `.ply`.

A mismatch between the weights and the model fails the run. The pipeline refuses any missing, unexpected or mismatched layer, so a randomly initialised head cannot produce a result.

### Tiled Scans: Progress and Early Refusal

A LAS, LAZ or E57 file above the memory budget is processed in tiles of up to 100,000 points. Tiles are not split below 5 m, so the number of tiles follows the area the scan covers. A scan of 46.5 million points in 9 tiles ran in about 3 minutes in the container. The same point count spread over 1,204 tiles ran in under 5 minutes, at about 0.2 seconds per tile.

The container keeps only the boxes at or above the run's `CONFIDENCE` from each tile. The overlap removal that follows compares every box with every box it keeps, so its time grows with the square of the box count, and a box below the threshold is not part of the result.

The container logs the plan and its progress without the file path:

```
Tile plan: 1204 tiles. The job has about 6864 s left for them.
Tile progress: 1 of 1204 tiles done, 47 s elapsed.
Tile progress: 317 of 1204 tiles done, 108 s elapsed.
```

A plan of up to 50 tiles logs a line for every tile. A larger plan logs at most one line a minute, and a line for the last tile.

The container refuses a run that cannot finish, as early as it can tell:

-   **Plan check.** When the plan is known, a plan that needs more than 1 second per tile of the time left is refused before any tile runs.
-   **Projection.** Tile 1 is not timed, because it carries the warm-up. After tile 6, the container takes the mean time of the tiles finished after the first and multiplies it by the tiles left. The run is refused when that exceeds the time left. The check repeats after every tile.

The time left is the job's 2-hour attempt duration, which the deployment passes to the container, less the time since the container started the run and 5 minutes for the sidecar and the report. The refusal ends the run as failed with exit 18 and this message, which names the file by its name only:

```
scan.laz covers too much area for one run. It is planned as 9000 tiles, which needs at least about 150 more minutes, and the job has about 114 minutes left. Crop or split the scan into smaller parts, or lower its extent, then run the pipeline again.
```

If the container does not know the attempt duration, it logs progress and refuses no run for its length. A run that is stopped at the time limit anyway ends with exit 143 and a message that names the time limit.

## Execution Logs

The execution's log view reads the pipeline's state machine log group and the container's log, which `openPipeline` registers together with the sub-execution when the AWS Batch job is submitted. The container's first lines name the pinned upstream commit that the image was built from.

## Security

The job role reads the asset buckets, and the input at its launch version. It writes only under the `output/` folders of the run area of each registered bucket, and, in the auxiliary bucket, only under `*/preview/PointCloudLabels/` (put and abort-multipart, with no read, list or delete). That grant covers that one folder name for every file and database of the bucket by design, because IAM cannot name the per-run key. The code binds the folder to the run's input: the Lambda that builds the launch and the container each refuse a folder that is not `{databaseId}/{input key}/preview/PointCloudLabels/` of this run's own input file. It reads only the configured weights keys, has no list permission on the weights bucket, and cannot delete anything. It reports success or failure through the task token. The job definition is not privileged, maps no devices and reserves one GPU.

The container confines the input key to the asset root, reads the weights from a local path with no URL, loads them in weights-only mode, hardens its environment and runs as a non-root user.

The native readers that parse an uploaded file (laspy with lazrs, pye57 and trimesh) run in the same process that holds the job role's credentials. The upstream project runs its readers in a separate process without credentials. A parse step without credentials is a possible follow-up. Until then, treat an uploaded point cloud as untrusted input to a process that can read the asset buckets, and keep `maxInputFileBytes` and the upload permissions in line with that.

## Image Build Inputs

The container image is built from the pinned upstream commit and from base images pinned by digest. The upstream Dockerfile fetches its one git dependency by commit and checks it, and its one download carries a checksum. It installs torch, the OpenMMLab packages (mmengine, mmcv, mmdet and mmdet3d) and a few other packages by version, without hashes, and the packages they depend on resolve when the image builds. Two builds of one commit can therefore differ in those packages. The pin audit that runs on each synth reads base images, git fetches and downloads; it does not read the pip installs. To fix the transitive packages, build the image once, record its package list, and keep that image.

## Partitions

The pipeline deploys on AWS Batch GPU compute in the private subnets with a NAT gateway. In the commercial and AWS GovCloud (US) partitions, `useCodeBuild: true` builds the image with AWS CodeBuild. The EU Sovereign Cloud template sets `useCodeBuild` to `false`, because AWS CodeBuild is not supported there, so the image is built with local Docker. Confirm that GPU instance families and public container registries are available in your partition before you enable the pipeline. The synth fetches the upstream project from GitHub and the image build pulls from public registries, so a partition without that internet access, such as the AWS China (`aws-cn`) partition and the ISO partitions, cannot build the image as shipped. In those partitions `useCodeBuild: true` only prints a warning at synth, so confirm that the image build works before you rely on it.

## Licenses

The upstream project is MIT-0. The container image also carries the AWS Deep Learning Containers and NVIDIA CUDA components, PyTorch, the OpenMMLab detector stack and MinkowskiEngine under their own licenses. VAMS ships no weights. Weights that you train inherit the terms of the training data; weights from the opt-in path carry non-commercial terms. The full list is in [Notices](../additional/notices.md#point-cloud-labeling-pipeline-model-and-dataset-notice) and the repository's `NOTICE.md`.

## Related

-   [Point Cloud Labeling: Training Weights](point-cloud-labeling-training.md)
-   [Coordinate Transform](coordinate-transform.md) reprojects point clouds.
-   [Gaussian Splatting](gaussian-splatting.md) shares this pipeline's GPU compute layout.
-   [Pipelines overview](overview.md)
