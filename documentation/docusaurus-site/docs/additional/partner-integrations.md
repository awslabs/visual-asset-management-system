# Partner Integrations

VAMS integrates with a range of open-source projects and licensed commercial solutions for 3D visualization, asset processing, data synchronization, and simulation. This page provides a reference of all significant integrations, their purpose, and how they connect to VAMS.

---

## Open-Source Integrations

The following open-source projects are integrated into VAMS as viewer plugins, processing pipelines, or utility components.

### 3D Viewers

| Integration                                       | Purpose                                                     | License               | VAMS Component                                              |
| ------------------------------------------------- | ----------------------------------------------------------- | --------------------- | ----------------------------------------------------------- |
| [Online 3D Viewer](https://3dviewer.net/)         | Web viewer for Rhinoceros 3D, AMF, BIM, OFF, VRML formats   | MIT                   | Viewer plugins (`online3d-viewer`, `online3d-viewer-rhino`) |
| [CesiumJS](https://cesium.com/platform/cesiumjs/) | Geospatial 3D tileset viewer with streaming support         | Apache-2.0            | Viewer plugin (`cesium-viewer`)                             |
| [Potree](https://potree.github.io/)               | Point cloud viewer for E57, LAS, LAZ formats                | BSD-2-Clause          | Viewer plugin (`potree-viewer`) + processing pipeline       |
| [BabylonJS](https://www.babylonjs.com/)           | Gaussian splat viewer for PLY, SPZ, SPLAT and SOG files     | Apache-2.0            | Viewer plugin (`gaussian-splat-viewer-babylonjs`)           |
| [PlayCanvas](https://playcanvas.com/)             | Gaussian splat viewer for PLY and SOG files                 | MIT                   | Viewer plugin (`gaussian-splat-viewer-playcanvas`)          |
| [Needle Engine](https://needle.tools/)            | USD format WASM viewer for .usd, .usda, .usdc, .usdz        | Apache-2.0 (Modified) | Viewer plugin (`needletools-usd-viewer`)                    |
| [Three.js](https://threejs.org/)                  | General-purpose 3D viewer for mesh and optional CAD formats | MIT                   | Viewer plugin (`threejs-viewer`)                            |

### Processing Pipelines

| Integration                                                                                                                                                 | Purpose                                                         | License               | VAMS Component                                               |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------- | --------------------- | ------------------------------------------------------------ |
| [Trimesh](https://trimesh.org/)                                                                                                                             | 3D mesh conversion and metadata extraction                      | MIT                   | 3D Basic Conversion pipeline, SYSTEM GenAI metadata pipeline |
| [CadQuery](https://github.com/CadQuery/cadquery)                                                                                                            | Open-standard CAD conversion and metadata extraction            | Apache-2.0 / LGPL-2.1 | SYSTEM GenAI metadata pipeline, 3D Thumbnail pipeline        |
| [Blender](https://www.blender.org/)                                                                                                                         | Preview file generation and metadata generation                 | GNU GPLv3             | GenAI Metadata 3D Labeling pipeline                          |
| [3D Reconstruction Toolkit](https://github.com/aws-solutions-library-samples/guidance-for-open-source-3d-reconstruction-toolbox-for-gaussian-splats-on-aws) | Gaussian splat generation from media files                      | MIT                   | Gaussian Splat Toolbox pipeline                              |
| [Point Cloud Object Detection on AWS](https://github.com/aws-samples/sample-point-cloud-object-detection-on-aws)                                            | Object detection in point clouds with operator-supplied weights | MIT-0                 | Point Cloud Labeling pipeline                                |
| [NVIDIA Isaac Lab](https://github.com/isaac-sim/IsaacSim)                                                                                                   | Reinforcement learning training and evaluation                  | Apache-2.0            | Isaac Lab Training pipeline                                  |

:::note
The Isaac Lab Training pipeline uses NVIDIA Isaac Sim container images, which are subject to the [NVIDIA Software License Agreement](https://docs.nvidia.com/ngc/gpu-cloud/ngc-catalog-user-guide/index.html#ngc-software-license). You must set `acceptNvidiaEula: true` in the configuration to deploy this pipeline.
:::

### Data Synchronization

| Integration                                        | Purpose                                                                                     | License                             | VAMS Component               |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------- | ----------------------------------- | ---------------------------- |
| [Garnet Framework](https://garnet-framework.tech/) | Push VAMS data changes to an external NGSI-LD knowledge graph                               | MIT-0                               | Addon (`useGarnetFramework`) |
| [Physna](https://physna.com/)                      | One-way sync of supported 3D/CAD files and metadata to a Physna tenant for geometric search | Commercial (Physna tenant required) | Addon (`usePhysnaSync`)      |

The Garnet Framework integration allows VAMS to synchronize database, asset, and file changes to a Garnet Framework deployment in the same AWS account. This enables building knowledge graph representations of your visual asset data. Configuration requires the Amazon SQS ingestion queue URL. The Garnet API endpoint and API token fields must also be set, although the add-on does not use them (see [Garnet Framework configuration](../developer/addon/garnet-framework.md#configuration)).

#### What gets indexed

When Garnet Framework integration is enabled, VAMS automatically creates and maintains NGSI-LD entities for:

1. **Databases** -- Complete database records including bucket associations and custom metadata.
2. **Assets** -- Full asset information including relationships, versions, and custom metadata.
3. **Asset Links** -- Relationship entities connecting assets (parent-child, related) with metadata.
4. **Files** -- Individual file entities with Amazon S3 information, attributes, and custom metadata.

#### NGSI-LD entity types

VAMS creates the following NGSI-LD entity types in the Garnet Framework:

| Entity Type     | URN Format                                               | Description                                |
| --------------- | -------------------------------------------------------- | ------------------------------------------ |
| `VAMSDatabase`  | `urn:vams:database:{databaseId}`                         | Database entities with bucket associations |
| `VAMSAsset`     | `urn:vams:asset:{databaseId}:{assetId}`                  | Asset entities with full metadata          |
| `VAMSAssetLink` | `urn:vams:assetlink:{assetLinkId}`                       | Asset relationship entities                |
| `VAMSFile`      | `urn:vams:file:{databaseId}:{assetId}:{encodedFilePath}` | File entities with Amazon S3 details       |

#### Event flow

Data changes flow through the following architecture:

1. **Amazon DynamoDB Streams** to Amazon SNS topics to Amazon SQS queues to Garnet indexer Lambda functions.
2. **Amazon S3 event notifications** to Amazon SNS topics to Amazon SQS queues to the Garnet file indexer Lambda function.
3. **Garnet indexer Lambda functions** convert data to NGSI-LD format and send to the external Garnet ingestion Amazon SQS queue.

VAMS maintains bidirectional relationships between entities and includes all custom metadata fields as NGSI-LD properties. When data is created or updated in VAMS, the corresponding NGSI-LD entity is automatically synchronized; deletions are not propagated (see [Garnet Framework limitations](../developer/addon/garnet-framework.md#limitations)).

:::tip[Reindexing existing data]
If you enable Garnet Framework integration on an existing VAMS deployment, use the reindex utility in the migration scripts (without clearing Amazon OpenSearch indexes) to publish existing assets and files to the Garnet Framework through the global notification queues. Existing databases and asset links are not reindexed; each reaches the Garnet Framework on its next change. See [Reindexing Existing Data](../developer/addon/garnet-framework.md#reindexing-existing-data).
:::

### Physna Sync

The Physna Sync [add-on](../developer/addons-overview.md) performs a one-way synchronization of supported VAMS files, file attributes, file metadata, and asset metadata into a Physna tenant. It is intended for customers who want Physna's geometric and semantic 3D search to index their VAMS asset corpus.

The synchronization runs in one direction, from VAMS to Physna.

The Physna add-on also includes a **Physna Viewer** plugin that embeds the Physna-hosted 3D/CAD viewer directly inside VAMS for files that have been synced. A VAMS-authorized endpoint applies both authorization tiers and returns a Physna viewer token to the browser, which loads the viewer directly from Physna; the Physna client credentials stay in AWS Secrets Manager and are never sent to the browser. That token carries no asset scope, so Physna-hosted viewer access is flat across every synced database — see [Physna Viewer](../developer/addon/physna-integration.md#physna-viewer) in the developer guide for the limitation and its side effects.

#### What gets synchronized

When the Physna Sync add-on is enabled:

1. **Files** -- Files whose extensions match Physna's supported set are uploaded on creation and removed on deletion.
2. **File metadata** -- Custom metadata and attributes attached to each file are sent alongside the upload and patched on subsequent metadata changes.
3. **Asset metadata** -- Asset-level metadata changes trigger a re-sync of metadata on every Physna asset under the VAMS asset's folder. Physna assets that no longer correspond to a VAMS file are removed.

#### Supported file types

VAMS uploads 3D/CAD geometry formats, documents (`txt`, `pdf`), and images (`gif`, `jpeg`, `jpg`, `png`) to Physna for indexing and search. Files outside the supported set are silently skipped. The embedded **Physna Viewer** renders only the 3D/CAD geometry formats — documents and images are synced for search but shown through VAMS's own viewers. See [Physna Integration](../developer/addon/physna-integration.md#supported-file-types) for the full extension lists.

#### Event flow

1. **Amazon S3 event notifications** for asset file uploads and deletions flow through Amazon SNS to a dedicated Amazon SQS queue consumed by the `physnaFileSync` Amazon Lambda function.
2. **Amazon DynamoDB Streams** on file metadata, file attribute, and asset metadata tables flow through Amazon SNS to the `physnaFileSync` and `physnaAssetSync` queues.
3. Each Lambda authenticates against Physna using OAuth2 client credentials stored in AWS Secrets Manager and calls the Physna API to create, update, or delete assets and their metadata.

:::tip[Learn more]
See [Physna Integration](../developer/addon/physna-integration.md) for configuration, architecture diagrams, metadata precedence rules, and troubleshooting guidance.
:::

### Cloud Workstations

| Integration                                                   | Purpose                                                                                                                                             | License    | VAMS Component               |
| ------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ---------- | ---------------------------- |
| [EDH](https://github.com/awslabs/engineering-development-hub) | Launch, connect to, renew, stop and delete Amazon DCV desktops on an EDH cluster, build desktop AMIs with EC2 Image Builder, and run container jobs | Apache-2.0 | Addon (`useEdhWorkstations`) |

The EDH Workstations [add-on](../developer/addons-overview.md) turns an EDH cluster in the same AWS account into a workstation provider for VAMS users, who launch Amazon DCV desktops from VAMS and open them in the browser. Administrators register desktop images and, with the add-on's optional features, build them from AMI recipes and run container jobs on the cluster.

:::tip[Learn more]
See [EDH Workstations Add-on](../developer/addon/edh-workstations/overview.md) for how the add-on works, its architecture, permissions and limits.
:::

---

## Licensed Commercial Integrations

The following integrations require separate commercial licenses from their respective vendors.

| Integration                                 | Purpose                                                  | License Type                 | VAMS Component                                                        |
| ------------------------------------------- | -------------------------------------------------------- | ---------------------------- | --------------------------------------------------------------------- |
| [RapidPipeline](https://rapidpipeline.com/) | Spatial data conversions and optimizations               | Commercial (AWS Marketplace) | Processing pipeline (`useRapidPipeline`)                              |
| [VNTANA](https://www.vntana.com/)           | 3D ModelOps: conversions, optimizations, and web viewing | Commercial (AWS Marketplace) | Viewer plugin (`vntana-viewer`) + Processing pipeline (`useModelOps`) |
| [Veerum](https://veerum.com/)               | Advanced 3D viewer for point clouds and 3D tilesets      | Commercial                   | Viewer plugin (`veerum-viewer`)                                       |
| [Miris](https://miris.com/)                 | Progressive streaming of USD files in the file viewer    | Commercial service           | Add-on (`useMirisStreaming`) + upload pipeline (`upload`)             |

### Enabling Licensed Integrations

#### Miris Spatial Streaming

The add-on and its optional upload pipeline require a Miris account, a Miris Integration Key stored in AWS Secrets Manager, and the commercial `aws` partition. See [Miris Spatial Streaming](../developer/addon/miris-spatial-streaming/overview.md).

#### RapidPipeline

RapidPipeline provides two deployment options in VAMS: Amazon ECS and Amazon EKS.

1. Subscribe to the RapidPipeline 3D Processor on the [AWS Marketplace](https://aws.amazon.com/marketplace/pp/prodview-zdg4blxeviyyi).
2. Set the container image URI in `app.pipelines.useRapidPipeline.useEcs.ecrContainerImageURI` or `app.pipelines.useRapidPipeline.useEks.ecrContainerImageURI`.
3. Enable the pipeline with `enabled: true`.
4. Redeploy the stack. The pipeline requires a VPC with public/private subnets for internet access to the AWS Marketplace.

#### VNTANA

![VNTANA 3D viewer and optimization interface](/img/vntana_viewer__20260323_v2.5.png)

VNTANA provides both a viewer plugin and a processing pipeline (ModelOps).

1. Subscribe to the VNTANA 3D Optimization Engine on the [AWS Marketplace](https://aws.amazon.com/marketplace/pp/prodview-ooio3bidshgy4).
2. For the processing pipeline, set the container image URI in `app.pipelines.useModelOps.ecrContainerImageURI` and enable with `enabled: true`.
3. For the viewer plugin, enable it in `web/src/visualizerPlugin/config/addonViewerConfig.json` (the add-on viewer configuration) by setting `"enabled": true` on the `vntana-viewer` entry. With the entry enabled, `npm install` in `web/` builds the VNTANA viewer bundle in `web/customInstalls/vntana`, and that build needs Node.js 22.12 or later, above the 22.0.0 minimum of the rest of the web build: one of its dependencies is an ES module that the build loads with `require()`.
4. Redeploy the stack.

#### Veerum

![Veerum 3D Viewer displaying a point cloud](/img/veerum_viewer_20260323_v2.5.png)

The Veerum 3D Viewer provides advanced visualization for point cloud and 3D tileset files.

1. Contact [Veerum](https://veerum.com/) to obtain a license.
2. Enable the viewer in `web/src/visualizerPlugin/config/addonViewerConfig.json` (the add-on viewer configuration) by setting `"enabled": true` on the `veerum-viewer` entry.
3. The Veerum Viewer requires the Potree Auto-Processing pipeline to be enabled for point cloud file loading.
4. For files in an [external S3 bucket](../deployment/external-s3-setup.md#step-2-configure-cors), the Veerum Viewer reads files through the VAMS streaming route, which redirects to Amazon S3 with `Origin: null`. Add `null` to the bucket's CORS `AllowedOrigins` next to the VAMS web origin (prefer `null` over `*`); see the exposure notes in that section. The Cesium 3D Tileset Viewer does not need this while its presigned-URL request hook is active, which is normal; if the hook cannot be installed it falls back to the streaming route and the bucket then needs `null` as well.
5. Rebuild and redeploy the web application.

---

## Integration Architecture

The following diagram illustrates how integrations connect to VAMS components:

```text
VAMS Web Application
  |-- Viewer Plugins (Online 3D Viewer, CesiumJS, Potree, BabylonJS,
  |                    PlayCanvas, Needle Engine, Three.js, VNTANA, Veerum)
  |
VAMS Backend
  |-- Processing Pipelines
  |     |-- AWS Batch (Fargate): Trimesh, CadQuery, Blender, 3D Recon Toolkit
  |     |-- AWS Batch (GPU): NVIDIA Isaac Lab
  |     |-- Amazon ECS: RapidPipeline, VNTANA ModelOps
  |     |-- Amazon EKS: RapidPipeline (EKS option)
  |
  |-- Addons
        |-- Amazon SQS --> Garnet Framework (Knowledge Graph)
        |-- Amazon SQS --> Physna Sync (Geometric 3D Search)
        |-- HTTPS --> EDH Workstations (Amazon DCV Desktops)
```

:::info
All pipeline integrations are optional and disabled by default. Enable only the integrations you need to minimize deployment complexity and cost. See the [Configuration Guide](../deployment/configuration-reference.md) for pipeline configuration details.
:::
