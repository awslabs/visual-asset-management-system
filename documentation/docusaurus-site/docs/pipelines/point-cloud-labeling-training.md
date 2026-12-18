# Point Cloud Labeling: Training Weights

The [Point Cloud Labeling pipeline](point-cloud-labeling.md) needs a weights file that you supply. This page describes a recipe that trains one from scratch on a dataset licensed for commercial use, so that the weights carry no non-commercial pretrained-checkpoint terms. The recipe belongs to the open-source [sample-point-cloud-object-detection-on-aws](https://github.com/aws-samples/sample-point-cloud-object-detection-on-aws) project (MIT-0), the same project the pipeline's container is built from.

:::info[Training runs outside VAMS]
VAMS does not train models. You run the recipe on a GPU instance in your own AWS account, with your own credentials, and then upload the result to Amazon S3 as described in [Supplying Weights](point-cloud-labeling.md#supplying-weights). No VAMS pipeline, role or workflow takes part in training, and nothing in VAMS downloads the dataset.
:::

## What the Recipe Produces

The recipe trains an FCAF3D detector (`fcaf3d_scannet`) from random initialization, with no pretrained checkpoint, on an indoor office dataset. It produces one file, `model.pth`, with nine classes: `door`, `window`, `desk`, `chair`, `cabinet`, `shelf`, `bin`, `board` and `screen`. The class names are stored in the file, and the pipeline reads them from it, so the sidecar's labels are these names.

| Item              | Value                                                             |
| :---------------- | :---------------------------------------------------------------- |
| Dataset           | CRAS-lab indoor point cloud dataset, Zenodo record 7948116        |
| Dataset license   | Creative Commons Attribution 4.0 International (CC BY 4.0)        |
| Architecture      | `fcaf3d_scannet`, trained from scratch (`base_weights: scratch`)  |
| Training config   | `configs/train_clean_indoor_craslab.yaml` in the upstream project |
| Training settings | 80 epochs, batch size 2, learning rate 0.001                      |
| Output            | `models/clean_indoor_craslab/model.pth`                           |

## Attribution

CC BY 4.0 requires attribution for the data and for weights and results derived from it. Keep this citation with the weights and with anything you publish from them:

> Abreu, N., Souza, R., Pinto, A., Matos, A., & Pires, M. (2023). _Indoor point cloud dataset for BIM related applications_. Zenodo. https://doi.org/10.5281/zenodo.7948116 (CC BY 4.0)

The weights you train carry the dataset's terms. You choose the weights' own license, within the dataset's terms.

## What You Need

-   A single-GPU Amazon EC2 instance with enough GPU memory for FCAF3D at batch size 2. The recipe's configuration states that it fits a 24 GB NVIDIA A10G, the GPU of the `g5` family. A 16 GB GPU may run out of memory.
-   Roughly 150 to 200 GB of Amazon EBS storage. The dataset archive is about 4.3 GB and unpacks to about 25 GB, and the converted scenes and checkpoints need space on top of that.
-   The MMDetection3D stack and MinkowskiEngine, built for your GPU. The upstream project's `docs/EC2_SETUP.md` and `scripts/setup-ec2.sh` install both at pinned versions.

## Steps

Run every step on the instance, in a clone of the upstream project at the commit your VAMS deployment pins (`.synced-commit` in the container log names it).

1. Download the dataset archive from the Zenodo record:

    ```bash
    mkdir -p data/craslab
    curl -L -o data/craslab/craslabannotated.zip \
        "https://zenodo.org/records/7948116/files/craslabannotated.zip?download=1"
    ```

    Compare the archive with the checksum shown on the Zenodo record's file list before you convert it:

    ```bash
    md5sum data/craslab/craslabannotated.zip
    ```

2. Convert the per-point labels into box-annotated training scenes:

    ```bash
    uv run python scripts/convert-zenodo-craslab.py \
        --input data/craslab/craslabannotated.zip \
        --out-dir data/craslab_scenes --downsample-voxel 0.03
    ```

    The archive holds one ASCII cloud of 21 registered scans, about 585 million points. The converter streams it and downsamples on the fly to bound memory, groups same-class points into instances, fits an axis-aligned box to each instance, and cuts the building into room-sized blocks. Structure classes (ceiling, floor, wall) and unassigned points are skipped as detection targets. The converter prints a count of instances per class.

3. Check the counts. Remove a class from `custom_classes` in `configs/train_clean_indoor_craslab.yaml` when the converter reports too few instances of it. The pipeline reads the class count from the finished file, so a smaller class list needs no change in VAMS.

4. Train:

    ```bash
    python -m pointcloud_detect.training.mmdet3d_trainer \
        --config configs/train_clean_indoor_craslab.yaml
    ```

5. Collect `models/clean_indoor_craslab/model.pth`, compute its SHA-256 and upload it to your weights bucket. Use `model.pth`, not an `epoch_*.pth` checkpoint, which does not load in the pipeline.

    ```bash
    sha256sum models/clean_indoor_craslab/model.pth
    aws s3 cp models/clean_indoor_craslab/model.pth s3://<weights-bucket>/weights/model.pth
    ```

6. Set `weights.models.fcaf3d_scannet.key` and `sha256` under `app.pipelines.usePointCloudLabeling` and deploy. See [Supplying Weights](point-cloud-labeling.md#supplying-weights).

## What the Recipe Does Not Tell You

:::warning[No quality metric]
The trainer disables validation and reports no accuracy figure. Evaluate the weights on scenes you trust before you rely on the detections. Without an evaluation, treat every detection as a proposal.
:::

-   The converter derives boxes from semantic labels, so every training box is axis-aligned with a heading of zero, and a box covers the points of one class that touch each other. Detections of oriented or touching objects reflect that.
-   The dataset is one office building. The weights recognize the nine office classes it labels, and may generalize poorly to other kinds of building or to outdoor scenes.
-   The number of training iterations per epoch depends on the number of converted blocks, which is known only after the converter finishes.

## Related

-   [Point Cloud Labeling Pipeline](point-cloud-labeling.md)
-   [Notices](../additional/notices.md#point-cloud-labeling-pipeline-model-and-dataset-notice)
